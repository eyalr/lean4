import Lean.Elab.Command

/-! Exercise the declaration hint on partial, saturated and invalid applications. -/
open Lean

private def planned (A : Type) (_a : A) (B : Type) (_b : B)
    (C : Type) (_c : C) (D : Type) (_d : D)
    (E : Type) (_e : E) (F : Type) (_f : F)
    (G : Type) (_g : G) (H : Type) (_h : H)
    (I : Type) (_i : I) (J : Type) (_j : J)
    (K : Type) (_k : K) (L : Type) (_l : L)
    (M : Type) (_m : M) (N : Type) (_n : N)
    (O : Type) (_o : O) (P : Type) (_p : P) : A := _a

run_meta do
  let env ← getEnv
  let f := mkConst ``planned
  let nat := mkConst ``Nat
  let mut args := #[]
  for i in [:16] do
    args := (args.push nat).push (mkRawNatLit i)
  for _ in [:2] do
    for n in [15, 16, 17, 31, 32] do
      let xs := args.extract 0 n
      let .ok ty := Kernel.check env {} (mkAppN f xs) | throwError "rejected {n}"
      if n == 32 then
        unless Expr.equal ty nat do throwError "wrong result"
      else
        unless ty.isForall do throwError "expected a function"
      for i in [:n] do
        let bad := xs.set! i (mkConst ``Bool.true)
        if (Kernel.check env {} (mkAppN f bad)).toOption.isSome then
          throwError "accepted bad argument {i} of {n}"
    if (Kernel.check env {} (mkAppN f (args.push nat))).toOption.isSome then
      throwError "accepted overapplication"
