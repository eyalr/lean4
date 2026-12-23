import Lean.Elab.Command

/-! A batch may cross a reducible function type. It must still check dependent
arguments, including those following a shared partial application. -/
open Lean

private def TailTy (A B : Type) :=
  (a : A) → (b : B) → a = a → b = b → A
private def eight (A : Type) (x : A) (B : Type) (_y : B) : TailTy A B :=
  fun _ _ _ _ => x

run_meta do
  let env ← getEnv
  let nat := mkConst ``Nat
  let bool := mkConst ``Bool
  let x := mkRawNatLit 3
  let y := mkConst ``Bool.true
  let refl := mkConst ``Eq.refl [.succ .zero]
  let px := mkApp2 refl nat x
  let py := mkApp2 refl bool y
  let bad := mkApp2 refl nat (mkRawNatLit 4)
  let f := mkConst ``eight
  let args := #[nat, x, bool, y, x, y, px, py]
  let check (e : Expr) (ok : Bool) : CoreM Unit := do
    unless (Kernel.check env {} e).toOption.isSome == ok do
      throwError "unexpected result for {e}"
  let .ok ty := Kernel.check env {} (mkAppN f args) | throwError "valid batch rejected"
  unless Expr.equal ty nat do throwError "wrong type"
  check (mkAppN f (args.set! 6 bad)) false
  check (mkAppN f (args.set! 7 px)) false
  check (mkAppN f (args.set! 3 x)) false
  let shared := mkAppN f (args.extract 0 6)
  let app := mkApp2 shared px py
  let add := mkConst ``Nat.add
  check (mkApp2 add app app) true
  check (mkApp2 add app (mkApp2 shared bad py)) false
  check (mkApp2 add (mkApp2 shared px px) app) false
