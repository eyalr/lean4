module

public meta import Lean.Elab.Command

/-! Check that the kernel substitutes borrowed application arguments in the correct
order across a wide dependent telescope, shared prefixes, and function-type reductions. -/

open Lean

private meta def checkType (env : Environment) (term expected : Expr) : CoreM Unit := do
  let .ok ty := Kernel.check env {} term | throwError "rejected valid application"
  unless ty == expected do throwError "inferred an incorrect type"

private meta def checkMismatch (env : Environment) (term badApp : Expr)
    (expectedDomain : Option Expr := none) : CoreM Unit := do
  let .error (.appTypeMismatch _ _ app fnTy _) := Kernel.check env {} term |
    throwError "expected an application type mismatch"
  unless app == badApp && fnTy.isForall && !fnTy.hasLooseBVars do
    throwError "reported an incorrect application or function type"
  if let some domain := expectedDomain then
    unless fnTy.bindingDomain! == domain do throwError "reported an incorrect domain"

-- The final binders refer back to two type arguments far apart in the spine.
private def wide (A : Type) (a : A)
    (_a03 _a04 _a05 _a06 _a07 _a08 _a09 _a10 _a11 _a12 : A)
    (_a13 _a14 _a15 _a16 _a17 _a18 _a19 _a20 _a21 _a22 : A)
    (_a23 _a24 _a25 _a26 _a27 _a28 _a29 _a30 _a31 _a32 : A)
    (B : Type)
    (_b34 _b35 _b36 _b37 _b38 _b39 _b40 _b41 _b42 _b43 : B)
    (_b44 _b45 _b46 _b47 _b48 _b49 _b50 _b51 _b52 _b53 : B)
    (_b54 _b55 _b56 _b57 _b58 _b59 _b60 _b61 _b62 _b63 _b64 : B)
    (_a65 : A) (_b66 : B) : A := a

run_meta do
  let env ← getEnv
  let f := mkConst ``wide
  let nat := mkConst ``Nat
  let bool := mkConst ``Bool
  let zero := mkRawNatLit 0
  let tt := mkConst ``Bool.true
  let ff := mkConst ``Bool.false
  let args := #[nat] ++ Array.replicate 31 zero ++ #[bool] ++ Array.replicate 31 tt ++ #[zero, tt]
  let tailTypes := Array.replicate 31 bool ++ #[nat, bool]
  for width in [33, 63, 64, 65, 66] do
    let prefixArgs := args.extract 0 width
    let remaining := tailTypes.extract (width - 33) tailTypes.size
    checkType env (mkAppN f prefixArgs) (remaining.foldr (mkForall Name.anonymous .default) nat)
    for i in [:width] do
      let bad := prefixArgs.set! i (if prefixArgs[i]! == zero then tt else zero)
      checkMismatch env (mkAppN f bad) (mkAppN f (bad.extract 0 (i + 1)))

  let over := mkApp (mkAppN f args) zero
  let .error (.funExpected _ _ app) := Kernel.check env {} over |
    throwError "expected overapplication to fail"
  unless app == over do throwError "reported an incorrect overapplication"

  -- Reuse a checked prefix with both long and single-argument suffixes.
  let add := mkConst ``Nat.add
  for width in [1, 17, 33, 65] do
    let shared := mkAppN f (args.extract 0 width)
    let suffix := args.extract width args.size
    let left := mkAppN shared suffix
    let right := mkAppN shared (suffix.set! (suffix.size - 1) ff)
    checkType env (mkApp2 add left right) nat
    let bad := mkAppN shared (suffix.set! (suffix.size - 1) zero)
    checkMismatch env (mkApp2 add left bad) bad (some bool)

private def Finish (A : Type) (a : A) (B : Type) (b : B) :=
  ((x : A) → (y : B) → x = a → y = b → A × B) → A × B

private def Middle (A : Type) (a : A) (B : Type) (b : B) :=
  (y : B) → y = b → Finish A a B b

private def staged (A : Type) (a : A) (B : Type) (b : B) : Middle A a B b :=
  fun _ _ k => k a b rfl rfl

private def argument (a : Nat) (b : Bool) (x : Nat) (y : Bool) (_ : x = a) (_ : y = b) :
    Nat × Bool := (x, y)

run_meta do
  let env ← getEnv
  let nat := mkConst ``Nat
  let bool := mkConst ``Bool
  let a := mkRawNatLit 7
  let b := mkConst ``Bool.true
  let other := mkConst ``Bool.false
  let refl (x : Expr) := mkApp2 (mkConst ``Eq.refl [1]) bool x
  let f := mkConst ``staged
  let args := #[nat, a, bool, b, b, refl b]
  let arg := mkConst ``argument
  let term := mkAppN f (args.push (mkApp2 arg a b))
  -- The spine crosses two hidden function types. The final domain mentions
  -- earlier arguments under further binders, so it needs full substitution.
  checkType env term (mkApp2 (mkConst ``Prod [0, 0]) nat bool)
  let badProof := mkAppN f ((args.set! 5 (refl other)).push (mkApp2 arg a b))
  let boolEq := mkApp3 (mkConst ``Eq [1]) bool b b
  checkMismatch env badProof badProof.appFn! (some boolEq)
  let badArg := mkAppN f (args.push (mkApp2 arg a other))
  checkMismatch env badArg badArg
