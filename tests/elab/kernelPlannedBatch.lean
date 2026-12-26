import Lean.Elab.Command

/-! Exercise the declaration hint on partial, saturated and invalid applications,
including dependent applications that span several batches and share a prefix. -/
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

-- The final two binders depend on types supplied in different earlier batches.
private def plannedWide (A : Type) (a : A)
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
  let f := mkConst ``plannedWide
  let nat := mkConst ``Nat
  let bool := mkConst ``Bool
  let zero := mkRawNatLit 0
  let tt := mkConst ``Bool.true
  let suffix := Array.replicate 31 tt
  let args := #[nat] ++ Array.replicate 31 zero ++ #[bool] ++ suffix ++ #[zero, tt]
  let suffixTypes := Array.replicate 31 bool ++ #[nat, bool]
  for n in [33, 63, 64, 65, 66] do
    let xs := args.extract 0 n
    let .ok ty := Kernel.check env {} (mkAppN f xs) | throwError "rejected {n} arguments"
    let expected := (suffixTypes.extract (n - 33) suffixTypes.size).foldr
      (mkForall Name.anonymous BinderInfo.default) nat
    unless ty == expected do
      throwError "wrong result for {n} arguments"
    for i in [:n] do
      let bad := xs.set! i (if xs[i]! == zero then tt else zero)
      if (Kernel.check env {} (mkAppN f bad)).toOption.isSome then
        throwError "accepted bad argument {i} of {n}"
  if (Kernel.check env {} (mkAppN f (args.push zero))).toOption.isSome then
    throwError "accepted wide overapplication"

  let shared := mkAppN f (args.extract 0 33)
  let left := mkAppN shared (suffix ++ #[zero, tt])
  let right := mkAppN shared (suffix ++ #[mkRawNatLit 1, tt])
  let add := mkConst ``Nat.add
  let .ok ty := Kernel.check env {} (mkApp2 add left right) |
    throwError "rejected applications with a shared prefix"
  unless ty == nat do
    throwError "wrong result for applications with a shared prefix"
  let badRight := mkAppN shared (suffix ++ #[tt, tt])
  if (Kernel.check env {} (mkApp2 add left badRight)).toOption.isSome then
    throwError "accepted a bad argument after a shared prefix"
