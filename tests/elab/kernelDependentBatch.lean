import Lean.Elab.Command

/-! Check simultaneous substitution across dependent domains, partial applications,
a reducible function type, and invalid arguments on either side of a batch boundary. -/
open Lean

def Family (α : Type) := α → α
def hiddenFn (α : Type) : Family α := fun x => x
def dependentTen (A : Type) (a : A) (B : Type) (b : B) (C : Type) (c : C)
    (D : Type) (d : D) (E : Type) (e : E) : A × B × C × D × E := (a, b, c, d, e)

run_meta do
  let env ← getEnv
  let nat := mkConst ``Nat
  let bool := mkConst ``Bool
  let x := mkRawNatLit 3
  let y := mkConst ``Bool.true
  let args := #[nat, x, bool, y, nat, x, bool, y, nat, x]
  let f := mkConst ``dependentTen
  let check (term : Expr) (valid : Bool) : CoreM Unit := do
    unless (Kernel.check env {} term).toOption.isSome == valid do
      throwError "unexpected checking result for {term}"
  for i in [:args.size+1] do
    check (mkAppN f (args.extract 0 i)) true
  let term := mkAppN f args
  let .ok ty := Kernel.check env {} term | throwError "rejected dependent application"
  let prod := fun a b => mkApp2 (mkConst ``Prod [0,0]) a b
  unless ty == prod nat (prod bool (prod nat (prod bool nat))) do throwError "wrong result type"
  for i in [:args.size] do
    let bad := if i % 2 == 0 then x else if i % 4 == 1 then y else x
    check (mkAppN f (args.set! i bad)) false
  check (mkApp term x) false
  check (mkApp2 (mkConst ``hiddenFn) nat x) true
  check (mkApp2 (mkConst ``hiddenFn) nat y) false
  check (mkLambda `a .default nat (mkAppN f (args.set! 1 (mkBVar 0)))) true
