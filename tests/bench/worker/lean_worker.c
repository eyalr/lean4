// Linux-only regression worker. Compile this file once as a client and once
// as an LD_PRELOAD library. The inherited broker socket distributes private
// client sockets to idle workers. Each worker forks from the genuine Lean
// executable before lean_main can initialize the runtime or start threads.
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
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
#include <sys/wait.h>
#include <unistd.h>

enum { INPUT, OUTPUT, ERROR, DIRECTORY, FD_COUNT };
enum { FALLBACK = -1, WORKER_ERROR = -2, MAX_PAYLOAD = 512 * 1024 };

struct request {
    dev_t device;
    ino_t inode;
    uint32_t argc;
    uint32_t bytes;
    mode_t mask;
    sigset_t blocked;
    sigset_t ignored;
    struct rlimit limits[RLIM_NLIMITS];
};

static int transfer(int fd, void *buffer, size_t bytes, int sending) {
    char *cursor = buffer;
    while (bytes) {
        ssize_t count = sending ? send(fd, cursor, bytes, MSG_NOSIGNAL)
                                : recv(fd, cursor, bytes, 0);
        if (count < 0 && errno == EINTR)
            continue;
        if (count <= 0)
            return -1;
        cursor += count;
        bytes -= (size_t)count;
    }
    return 0;
}

static ssize_t transfer_fds(int socket_fd, int fds[], size_t count, int sending) {
    char marker = 0;
    size_t expected = count * sizeof(int);
    struct iovec data = { &marker, sizeof(marker) };
    union {
        struct cmsghdr align;
        char bytes[CMSG_SPACE(FD_COUNT * sizeof(int))];
    } ancillary = { 0 };
    struct msghdr message = {
        .msg_iov = &data,
        .msg_iovlen = 1,
        .msg_control = ancillary.bytes,
        .msg_controllen = CMSG_SPACE(expected),
    };
    struct cmsghdr *control = CMSG_FIRSTHDR(&message);
    ssize_t result;
    if (sending) {
        control->cmsg_level = SOL_SOCKET;
        control->cmsg_type = SCM_RIGHTS;
        control->cmsg_len = CMSG_LEN(expected);
        memcpy(CMSG_DATA(control), fds, expected);
        do {
            result = sendmsg(socket_fd, &message, MSG_NOSIGNAL);
        } while (result < 0 && errno == EINTR);
        return result;
    }
    do {
        result = recvmsg(socket_fd, &message, MSG_CMSG_CLOEXEC);
    } while (result < 0 && errno == EINTR);
    if (result <= 0)
        return result;
    control = CMSG_FIRSTHDR(&message);
    if (!control || control->cmsg_level != SOL_SOCKET || control->cmsg_type != SCM_RIGHTS)
        return -1;
    size_t delivered = (control->cmsg_len - CMSG_LEN(0)) / sizeof(int);
    int *received = (int *)CMSG_DATA(control);
    for (size_t i = 0; i < delivered; ++i) {
        if (i < count)
            fds[i] = received[i];
        else
            close(received[i]);
    }
    return delivered == count && !(message.msg_flags & MSG_CTRUNC) ? result : -1;
}

#ifdef LEAN_WORKER_PRELOAD

static int single_threaded(void) {
    DIR *tasks = opendir("/proc/self/task");
    if (!tasks)
        return 0;
    unsigned count = 0;
    struct dirent *entry;
    while ((entry = readdir(tasks)))
        count += entry->d_name[0] != '.';
    closedir(tasks);
    return count == 1;
}

static int ordinary_startup_env(char *const environment[]) {
    // Only permit ordinary loader settings. Environment read by Lean itself is
    // exchanged in full before its runtime or the search path is initialized.
    const char *prefixes[] = {
        "LD_", "GLIBC_TUNABLES=", "MALLOC_", "ASAN_", "LSAN_", "MSAN_",
        "TSAN_", "UBSAN_", "HWASAN_", "GCONV_PATH=", "LOCPATH=",
    };
    for (size_t i = 0; i < sizeof(prefixes) / sizeof(*prefixes); ++i) {
        size_t prefix_size = strlen(prefixes[i]);
        for (char *const *entry = environment; *entry; ++entry)
            if (strncmp(*entry, prefixes[i], prefix_size) == 0)
                return 0;
    }
    return 1;
}

static int finish_child(pid_t child, int connection) {
    struct pollfd watched[] = {
        { .fd = (int)syscall(SYS_pidfd_open, child, 0), .events = POLLIN },
        { .fd = connection, .events = POLLIN },
    };
    int result = -1;
    if (watched[0].fd >= 0) {
        do {
            result = poll(watched, 2, -1);
        } while (result < 0 && errno == EINTR);
        close(watched[0].fd);
    }
    if (watched[0].fd < 0 || result < 0 || watched[1].revents) {
        kill(-child, SIGKILL);
        kill(child, SIGKILL);
    }

    int status = 0;
    pid_t waited;
    do {
        waited = waitpid(child, &status, 0);
    } while (waited < 0 && errno == EINTR);
    return waited == child ? status : WORKER_ERROR;
}

static int serve(int broker, int ready, int counts, int (*real_main)(int, char **)) {
    struct stat executable;
    int self = (int)syscall(SYS_pidfd_open, getpid(), 0);
    if (self < 0 || !single_threaded() || stat("/proc/self/exe", &executable) < 0)
        return 125;
    close(self);
    unsetenv("LD_PRELOAD"); // The launcher added our own narrow interposition.
    int ordinary_loader = ordinary_startup_env(environ);
    signal(SIGCHLD, SIG_DFL);
    if (write(ready, "R", 1) != 1)
        return 125;
    close(ready);

    for (;;) {
        int connection = -1;
        ssize_t received = transfer_fds(broker, &connection, 1, 0);
        if (received <= 0) {
            if (connection >= 0)
                close(connection);
            return received == 0 ? 0 : 125;
        }

        struct request request = { 0 };
        int fds[FD_COUNT] = { -1, -1, -1, -1 };
        int status = FALLBACK;
        char *payload = NULL;
        char **items = NULL;
        if (transfer_fds(connection, fds, FD_COUNT, 0) != 1 ||
            transfer(connection, &request, sizeof(request), 0) < 0 ||
            request.bytes > MAX_PAYLOAD || request.argc == 0 ||
            request.argc > request.bytes)
            goto reply;

        payload = malloc(request.bytes);
        if (!payload || transfer(connection, payload, request.bytes, 0) < 0 ||
            payload[request.bytes - 1] != '\0' ||
            request.device != executable.st_dev || request.inode != executable.st_ino)
            goto reply;
        size_t count = 0;
        for (size_t i = 0; i < request.bytes; ++i)
            count += payload[i] == '\0';
        if (count < request.argc)
            goto reply;

        items = calloc(count + 2, sizeof(*items));
        if (!items)
            goto reply;
        char *item = payload;
        for (size_t i = 0; i < count; ++i) {
            items[i + (i >= request.argc)] = item;
            item += strlen(item) + 1;
        }
        char **environment = items + request.argc + 1;
        if (!ordinary_loader || !ordinary_startup_env(environment))
            goto reply;

        // The test harness lowers the soft stack limit. Any other resource
        // limit difference requires an ordinary exec from the test process.
        for (int i = 0; i < RLIM_NLIMITS; ++i) {
            struct rlimit limit;
            if (getrlimit(i, &limit) < 0 || request.limits[i].rlim_max != limit.rlim_max ||
                (i != RLIMIT_STACK && request.limits[i].rlim_cur != limit.rlim_cur))
                goto reply;
        }

        struct pollfd peer = { .fd = connection, .events = POLLRDHUP };
        if (poll(&peer, 1, 0) != 0)
            goto reply;
        pid_t parent = getpid();
        pid_t child = fork();
        if (child == 0) {
            if (prctl(PR_SET_PDEATHSIG, SIGKILL) < 0 || getppid() != parent ||
                setpgid(0, 0) < 0 || fchdir(fds[DIRECTORY]) < 0 ||
                setrlimit(RLIMIT_STACK, &request.limits[RLIMIT_STACK]) < 0)
                _exit(125);
            umask(request.mask);
            for (int i = INPUT; i <= ERROR; ++i)
                if (dup2(fds[i], i) < 0)
                    _exit(125);
            for (int i = 0; i < FD_COUNT; ++i)
                close(fds[i]);
            close(connection);
            close(broker);
            close(counts);
            for (int signum = 1; signum < NSIG; ++signum) {
                struct sigaction action;
                if (sigismember(&request.ignored, signum) == 1)
                    signal(signum, SIG_IGN);
                else if (sigaction(signum, NULL, &action) == 0 && action.sa_handler == SIG_IGN)
                    signal(signum, SIG_DFL);
            }
            sigprocmask(SIG_SETMASK, &request.blocked, NULL);
            environ = environment;
            program_invocation_name = items[0];
            program_invocation_short_name = items[0];

            // Keep both argv and environ alive through lean's exit finalizer.
            return real_main((int)request.argc, items);
        }
        if (child > 0) {
            // Also set the group from the parent to cover client disconnect
            // before the child has run at all.
            setpgid(child, child);
            for (int i = 0; i < FD_COUNT; ++i) {
                close(fds[i]);
                fds[i] = -1;
            }
            status = finish_child(child, connection);
            if (write(counts, ".", 1) != 1)
                status = WORKER_ERROR;
        }

    reply:
        transfer(connection, &status, sizeof(status), 1);
        for (int i = 0; i < FD_COUNT; ++i)
            if (fds[i] >= 0)
                close(fds[i]);
        close(connection);
        free(items);
        free(payload);
    }
}

int lean_main(int argc, char **argv) {
    int (*real_main)(int, char **) = dlsym(RTLD_NEXT, "lean_main");
    if (!real_main)
        return 125;
    const char *broker = getenv("LEAN_TEST_WORKER_BROKER_FD");
    const char *ready = getenv("LEAN_TEST_WORKER_READY_FD");
    const char *counts = getenv("LEAN_TEST_WORKER_COUNTS_FD");
    if (!broker || !ready || !counts)
        return real_main(argc, argv);
    const char *parent = getenv("LEAN_TEST_WORKER_LAUNCHER_PID");
    if (!parent || prctl(PR_SET_PDEATHSIG, SIGKILL) < 0 || getppid() != atoi(parent))
        return 125;
    return serve(atoi(broker), atoi(ready), atoi(counts), real_main);
}

#else

static int add_string(char *payload, size_t *used, const char *value) {
    size_t bytes = strlen(value) + 1;
    if (bytes > MAX_PAYLOAD - *used)
        return -1;
    memcpy(payload + *used, value, bytes);
    *used += bytes;
    return 0;
}

static int request_run(int broker, const char *executable, int argc, char **argv) {
    if (broker <= STDERR_FILENO || fcntl(STDIN_FILENO, F_GETFD) < 0 ||
        fcntl(STDOUT_FILENO, F_GETFD) < 0 || fcntl(STDERR_FILENO, F_GETFD) < 0)
        return FALLBACK;
    struct stat identity;
    if (stat(executable, &identity) < 0)
        return FALLBACK;
    struct request request = {
        .device = identity.st_dev,
        .inode = identity.st_ino,
        .argc = (uint32_t)argc,
    };
    request.mask = umask(0);
    umask(request.mask);
    if (sigprocmask(SIG_SETMASK, NULL, &request.blocked) < 0)
        return FALLBACK;
    sigemptyset(&request.ignored);
    for (int signum = 1; signum < NSIG; ++signum) {
        struct sigaction action;
        if (sigaction(signum, NULL, &action) == 0 && action.sa_handler == SIG_IGN)
            sigaddset(&request.ignored, signum);
    }
    for (int i = 0; i < RLIM_NLIMITS; ++i)
        if (getrlimit(i, &request.limits[i]) < 0)
            return FALLBACK;

    int status = FALLBACK;
    char *payload = malloc(MAX_PAYLOAD);
    if (!payload)
        return FALLBACK;
    size_t used = 0;
    for (int i = 0; i < argc; ++i)
        if (add_string(payload, &used, argv[i]) < 0)
            goto release;
    for (char **entry = environ; *entry; ++entry)
        if (add_string(payload, &used, *entry) < 0)
            goto release;
    request.bytes = (uint32_t)used;

    int connection[2];
    int fds[FD_COUNT] = {
        STDIN_FILENO, STDOUT_FILENO, STDERR_FILENO,
        open(".", O_PATH | O_DIRECTORY | O_CLOEXEC),
    };
    if (fds[DIRECTORY] >= 0 && socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, connection) == 0) {
        if (transfer_fds(broker, &connection[1], 1, 1) == 1) {
            close(connection[1]);
            connection[1] = -1;
            // A transport failure after sending may mean the test already ran.
            status = WORKER_ERROR;
            if (transfer_fds(connection[0], fds, FD_COUNT, 1) == 1 &&
                transfer(connection[0], &request, sizeof(request), 1) == 0 &&
                transfer(connection[0], payload, used, 1) == 0) {
                int reply;
                if (transfer(connection[0], &reply, sizeof(reply), 0) == 0)
                    status = reply;
            }
        }
        close(connection[0]);
        if (connection[1] >= 0)
            close(connection[1]);
    }
    if (fds[DIRECTORY] >= 0)
        close(fds[DIRECTORY]);

release:
    free(payload);
    return status;
}

int main(int argc, char **argv) {
    if (argc < 2)
        return 125;
    const char *broker_env = getenv("LEAN_TEST_WORKER_FD");
    int broker = broker_env ? atoi(broker_env) : -1;
    int type;
    socklen_t type_size = sizeof(type);
    if (broker <= STDERR_FILENO ||
        getsockopt(broker, SOL_SOCKET, SO_TYPE, &type, &type_size) < 0 || type != SOCK_SEQPACKET)
        broker = -1;
    unsetenv("LEAN_TEST_WORKER_FD");
    unsetenv("LEAN_TEST_WORKER_CLIENT");

    const char *executable = argv[1];
    argv[1] = "lean";
    setenv("_", executable, 1);
    int status = request_run(broker, executable, argc - 1, argv + 1);
    if (broker > STDERR_FILENO)
        close(broker);
    if (status == FALLBACK) {
        execv(executable, argv + 1);
        int error = errno;
        perror(executable);
        return error == ENOENT ? 127 : 126;
    }
    if (status >= 0 && WIFEXITED(status))
        return WEXITSTATUS(status);
    if (status >= 0 && WIFSIGNALED(status)) {
        int signum = WTERMSIG(status);
        struct rlimit no_core = { 0, 0 };
        setrlimit(RLIMIT_CORE, &no_core);
        signal(signum, SIG_DFL);
        sigset_t signals;
        sigemptyset(&signals);
        sigaddset(&signals, signum);
        sigprocmask(SIG_UNBLOCK, &signals, NULL);
        raise(signum);
        return 128 + signum;
    }
    fputs("Lean regression worker lost the test process\n", stderr);
    return 125;
}
#endif
