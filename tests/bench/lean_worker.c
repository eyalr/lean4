// Linux prototype: preload Lean's shared library, then run each request in
// a fresh child. Lean initialization itself starts a thread.
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

enum { ERROR = 125, DESCRIPTORS = 4, MAX_REQUEST = 512 * 1024, JOBS = 256 };

struct request {
    uint32_t argc, bytes;
    mode_t mask;
    struct rlimit limits[RLIM_NLIMITS];
};

struct job {
    pid_t child;
    int pidfd, connection;
};

struct lean_cli {
    int (*main)(int, char **);
    void (*finalize)(int);
    char *program;
    char *libdir;
};

static volatile sig_atomic_t stopping;

static void stop(int signal_number) {
    (void)signal_number;
    stopping = 1;
}

static int transfer(int fd, void *buffer, size_t size, int writing) {
    char *cursor = buffer;
    while (size) {
        ssize_t count = writing ? send(fd, cursor, size, MSG_NOSIGNAL)
                                : recv(fd, cursor, size, 0);
        if (count < 0 && errno == EINTR)
            continue;
        if (count <= 0)
            return -1;
        cursor += count;
        size -= (size_t)count;
    }
    return 0;
}

static ssize_t pass_fds(int fd, int *fds, size_t count, int writing) {
    char byte = 0;
    struct iovec iov = { &byte, 1 };
    union {
        struct cmsghdr align;
        unsigned char data[CMSG_SPACE(DESCRIPTORS * sizeof(int))];
    } control = { 0 };
    size_t size = count * sizeof(int);
    struct msghdr msg = {
        .msg_iov = &iov, .msg_iovlen = 1,
        .msg_control = control.data, .msg_controllen = CMSG_SPACE(size),
    };
    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
    ssize_t received;
    if (writing) {
        cmsg->cmsg_level = SOL_SOCKET;
        cmsg->cmsg_type = SCM_RIGHTS;
        cmsg->cmsg_len = CMSG_LEN(size);
        memcpy(CMSG_DATA(cmsg), fds, size);
        do {
            received = sendmsg(fd, &msg, MSG_NOSIGNAL);
        } while (received < 0 && errno == EINTR);
        return received;
    }

    do {
        received = recvmsg(fd, &msg, MSG_CMSG_CLOEXEC);
    } while (received < 0 && errno == EINTR && !stopping);
    if (received <= 0)
        return received;
    cmsg = CMSG_FIRSTHDR(&msg);
    if (!cmsg || cmsg->cmsg_level != SOL_SOCKET || cmsg->cmsg_type != SCM_RIGHTS)
        return -1;
    size_t delivered = (cmsg->cmsg_len - CMSG_LEN(0)) / sizeof(int);
    int *actual = (int *)CMSG_DATA(cmsg);
    for (size_t i = 0; i < delivered; ++i) {
        if (i < count)
            fds[i] = actual[i];
        else
            close(actual[i]);
    }
    return delivered == count && !(msg.msg_flags & MSG_CTRUNC) ? received : -1;
}

static int single_threaded(void) {
    DIR *tasks = opendir("/proc/self/task");
    if (!tasks)
        return 0;
    int count = 0;
    struct dirent *entry;
    while ((entry = readdir(tasks)))
        count += entry->d_name[0] != '.';
    closedir(tasks);
    return count == 1;
}

static void finish_job(struct job job, int cancel) {
    if (cancel) {
        kill(-job.child, SIGKILL);
        kill(job.child, SIGKILL);
    }
    int status;
    pid_t waited;
    do {
        waited = waitpid(job.child, &status, 0);
    } while (waited < 0 && errno == EINTR);
    if (!cancel && waited == job.child)
        transfer(job.connection, &status, sizeof(status), 1);
    close(job.connection);
    if (job.pidfd >= 0)
        close(job.pidfd);
}

static void launch_child(const struct lean_cli *cli, struct request *request, char **items,
                         int fds[DESCRIPTORS], pid_t parent) {
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) < 0 || getppid() != parent ||
        setpgid(0, 0) < 0 || fchdir(fds[3]) < 0)
        _exit(ERROR);
    for (int i = 0; i < 3; ++i)
        if (dup2(fds[i], i) < 0)
            _exit(ERROR);
    if (syscall(SYS_close_range, 3U, UINT_MAX, 0U) < 0)
        _exit(ERROR);
    for (int i = 0; i < RLIM_NLIMITS; ++i) {
        struct rlimit existing;
        if (getrlimit(i, &existing) < 0)
            _exit(ERROR);
        if ((existing.rlim_cur != request->limits[i].rlim_cur ||
             existing.rlim_max != request->limits[i].rlim_max) &&
            setrlimit(i, &request->limits[i]) < 0)
            _exit(ERROR);
    }
    umask(request->mask);
    signal(SIGTERM, SIG_DFL);
    signal(SIGINT, SIG_DFL);
    environ = items + request->argc + 1;
    unsetenv("LEAN_TEST_WORKER_CLIENT");
    unsetenv("LEAN_TEST_WORKER_FD");
    unsetenv("LEAN_TEST_WORKER_LEAN");
    // The CLI infers its built-in library path from its executable, which
    // is this helper. Append the selected stage after the user's search path.
    const char *extra = getenv("LEAN_PATH");
    char *search = NULL;
    if (extra && asprintf(&search, "%s:%s", extra, cli->libdir) < 0)
        _exit(ERROR);
    if (setenv("LEAN_PATH", search ? search : cli->libdir, 1) < 0)
        _exit(ERROR);
    free(search);
    items[0] = cli->program;
    program_invocation_name = items[0];
    program_invocation_short_name = "lean";
    int status = cli->main((int)request->argc, items);
    cli->finalize(status);
    exit(status);
}

static int launch_job(int connection, const struct lean_cli *cli, struct job *job) {
    struct request request;
    int fds[DESCRIPTORS] = { -1, -1, -1, -1 };
    char *payload = NULL;
    char **items = NULL;
    int result = -1;
    // An incomplete request cannot monopolize the launcher indefinitely.
    struct timeval timeout = { .tv_sec = 2 };
    if (setsockopt(connection, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) < 0 ||
        pass_fds(connection, fds, DESCRIPTORS, 0) != 1 ||
        transfer(connection, &request, sizeof(request), 0) < 0 ||
        !request.argc || request.argc > request.bytes || request.bytes > MAX_REQUEST)
        goto done;
    payload = malloc(request.bytes);
    if (!payload || transfer(connection, payload, request.bytes, 0) < 0 ||
        payload[request.bytes - 1] != '\0')
        goto done;

    size_t count = 0;
    for (size_t i = 0; i < request.bytes; ++i)
        count += payload[i] == '\0';
    if (count < request.argc)
        goto done;
    items = calloc(count + 2, sizeof(*items));
    if (!items)
        goto done;
    char *word = payload;
    for (size_t i = 0; i < count; ++i) {
        items[i + (i >= request.argc)] = word;
        word += strlen(word) + 1;
    }

    struct pollfd peer = { .fd = connection, .events = POLLRDHUP };
    if (poll(&peer, 1, 0) != 0)
        goto done;
    pid_t parent = getpid();
    pid_t child = fork();
    if (child == 0)
        launch_child(cli, &request, items, fds, parent);
    if (child < 0)
        goto done;
    setpgid(child, child);
    int pidfd = (int)syscall(SYS_pidfd_open, child, 0);
    if (pidfd < 0) {
        kill(child, SIGKILL);
        while (waitpid(child, NULL, 0) < 0 && errno == EINTR) {}
        goto done;
    }
    *job = (struct job){ .child = child, .pidfd = pidfd, .connection = connection };
    result = 0;
done:
    for (size_t i = 0; i < DESCRIPTORS; ++i)
        if (fds[i] >= 0)
            close(fds[i]);
    free(items);
    free(payload);
    return result;
}

static int serve(int broker, const char *stage) {
    char *library = NULL, *libdir = NULL;
    struct lean_cli cli = { 0 };
    if (asprintf(&libdir, "%s/lib/lean", stage) < 0 ||
        asprintf(&cli.program, "%s/bin/lean", stage) < 0)
        return ERROR;
    cli.libdir = realpath(libdir, NULL);
    free(libdir);
    char *executable_dir = realpath(cli.program, NULL);
    if (!cli.libdir || !executable_dir)
        return ERROR;
    *strrchr(executable_dir, '/') = '\0';
    // Snapshot closure relocation uses the dynamic loader's literal path.
    char *stage_library = NULL;
    if (asprintf(&library, "%s/../lib/lean/libleanshared.so", executable_dir) < 0 ||
        asprintf(&stage_library, "%s/libleanshared.so", cli.libdir) < 0)
        return ERROR;
    free(executable_dir);
    struct stat candidate, selected;
    if (stat(library, &candidate) < 0 || stat(stage_library, &selected) < 0 ||
        candidate.st_dev != selected.st_dev || candidate.st_ino != selected.st_ino) {
        fputs("lean_worker: executable and stage disagree on libleanshared.so\n", stderr);
        return ERROR;
    }
    free(stage_library);
    void *module = dlopen(library, RTLD_NOW | RTLD_GLOBAL);
    if (!module) {
        fprintf(stderr, "lean_worker: %s\n", dlerror());
        return ERROR;
    }
    free(library);
    cli.main = dlsym(module, "lean_main");
    cli.finalize = dlsym(module, "lean_finalize_for_exit_with_code");
    int pidfd = (int)syscall(SYS_pidfd_open, getpid(), 0);
    if (!cli.main || !cli.finalize || !single_threaded() || pidfd < 0) {
        fputs("lean_worker: preloaded Lean must have one thread and pidfd support\n", stderr);
        return ERROR;
    }
    close(pidfd);
    struct sigaction stop_action = { .sa_handler = stop };
    sigemptyset(&stop_action.sa_mask);
    sigaction(SIGINT, &stop_action, NULL);
    sigaction(SIGTERM, &stop_action, NULL);
    signal(SIGCHLD, SIG_DFL);
    fputs("ready\n", stderr);

    struct job jobs[JOBS];
    int count = 0;
    int status = 0;
    while (!stopping && (broker >= 0 || count)) {
        struct pollfd watched[1 + 2 * JOBS];
        watched[0] = (struct pollfd){ .fd = count < JOBS ? broker : -1, .events = POLLIN };
        for (int i = 0; i < count; ++i) {
            watched[1 + 2 * i] = (struct pollfd){ .fd = jobs[i].pidfd, .events = POLLIN };
            watched[2 + 2 * i] = (struct pollfd){ .fd = jobs[i].connection, .events = POLLIN };
        }
        if (poll(watched, (nfds_t)(1 + 2 * count), 500) < 0) {
            if (errno == EINTR)
                continue;
            status = ERROR;
            break;
        }
        for (int i = count - 1; i >= 0; --i) {
            int disconnected = watched[2 + 2 * i].revents != 0;
            if (disconnected || watched[1 + 2 * i].revents) {
                finish_job(jobs[i], disconnected);
                jobs[i] = jobs[--count];
            }
        }
        if (watched[0].revents) {
            int connection = -1;
            ssize_t received = pass_fds(broker, &connection, 1, 0);
            if (received == 0) {
                close(broker);
                broker = -1;
            }
            if (connection >= 0) {
                if (received == 1 && launch_job(connection, &cli, &jobs[count]) == 0)
                    ++count;
                else
                    close(connection);
            }
        }
    }

    while (count)
        finish_job(jobs[--count], 1);
    if (broker >= 0)
        close(broker);
    free(cli.libdir);
    free(cli.program);
    return status;
}

static int private_client(int broker) {
    int connection[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, connection) < 0)
        return -1;
    int sent = pass_fds(broker, &connection[1], 1, 1) == 1;
    close(connection[1]);
    close(broker);
    if (!sent) {
        close(connection[0]);
        return -1;
    }
    return connection[0];
}

static int append(char *payload, size_t *used, const char *word) {
    size_t length = strlen(word) + 1;
    if (length > MAX_REQUEST - *used)
        return -1;
    memcpy(payload + *used, word, length);
    *used += length;
    return 0;
}

static int client(int connection, int argc, char **argv) {
    struct request request = { .argc = (uint32_t)argc };
    request.mask = umask(0);
    umask(request.mask);
    for (int i = 0; i < RLIM_NLIMITS; ++i)
        if (getrlimit(i, &request.limits[i]) < 0)
            return -1;
    char *payload = malloc(MAX_REQUEST);
    if (!payload)
        return -1;
    size_t used = 0;
    for (int i = 0; i < argc; ++i)
        if (append(payload, &used, argv[i]) < 0)
            return -1;
    for (char **entry = environ; *entry; ++entry)
        if (append(payload, &used, *entry) < 0)
            return -1;

    request.bytes = (uint32_t)used;
    int fds[DESCRIPTORS] = { STDIN_FILENO, STDOUT_FILENO, STDERR_FILENO,
                             open(".", O_PATH | O_DIRECTORY | O_CLOEXEC) };
    int status;
    if (fds[3] < 0 ||
        pass_fds(connection, fds, DESCRIPTORS, 1) != 1 ||
        transfer(connection, &request, sizeof(request), 1) < 0 ||
        transfer(connection, payload, used, 1) < 0 ||
        transfer(connection, &status, sizeof(status), 0) < 0)
        return -1;
    close(fds[3]);
    close(connection);
    free(payload);
    if (WIFEXITED(status))
        return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) {
        int number = WTERMSIG(status);
        struct rlimit no_core = { 0, 0 };
        setrlimit(RLIMIT_CORE, &no_core);
        signal(number, SIG_DFL);
        sigset_t unblock;
        sigemptyset(&unblock);
        sigaddset(&unblock, number);
        sigprocmask(SIG_UNBLOCK, &unblock, NULL);
        raise(number);
        return 128 + number;
    }
    return -1;
}

static int broker_fd(const char *argument) {
    char *end;
    long number = strtol(argument, &end, 10);
    if (!*argument || *end || number <= STDERR_FILENO || number > INT_MAX)
        return -1;
    int type;
    socklen_t size = sizeof(type);
    int fd = (int)number;
    if (getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &size) < 0 || type != SOCK_SEQPACKET)
        return -1;
    return fd;
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fputs("usage: lean_worker --serve-fd FD STAGE\n"
              "       lean_worker --client-fd FD [LEAN_ARGS...]\n", stderr);
        return 2;
    }
    int fd = broker_fd(argv[2]);
    if (fd < 0) {
        fputs("lean_worker: invalid inherited broker\n", stderr);
        return ERROR;
    }
    if (argc == 4 && !strcmp(argv[1], "--serve-fd")) {
        char *stage = realpath(argv[3], NULL);
        if (!stage) {
            perror("lean_worker: stage");
            return ERROR;
        }
        int result = serve(fd, stage);
        free(stage);
        return result;
    }
    if (!strcmp(argv[1], "--client-fd")) {
        int connection = private_client(fd);
        if (connection < 0) {
            fputs("lean_worker: could not connect to worker\n", stderr);
            return ERROR;
        }
        argv[2] = "lean";
        int result = client(connection, argc - 2, argv + 2);
        if (result < 0) {
            fputs("lean_worker: worker request failed\n", stderr);
            return ERROR;
        }
        return result;
    }
    return 2;
}
