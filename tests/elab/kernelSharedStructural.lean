import Lean.Elab.Command

/-! Compare structurally equal applications with a common prefix, and
check that differences in arguments and binder annotations still matter. -/
open Lean
run_meta do
  let nat := mkConst ``Nat
  let id1 := mkLambda `x .default nat (mkBVar 0)
  let id2 := mkLambda `y .implicit nat (mkBVar 0)
  let other := mkLambda `x .default nat (mkRawNatLit 0)
  let f := mkConst ``Nat.add
  for n in [0, 1, 8, 64, 512] do
    let pre := mkAppN f (Array.replicate n nat)
    let a := mkApp pre id1
    let b := mkApp pre id2
    let c := mkApp pre other
    unless a == b && !(Expr.equal a b) do throwError "binder comparison failed"
    unless a != c && !(Expr.equal a c) do throwError "unequal argument accepted"
    let d := mkApp (mkAppN (mkConst ``Nat.mul) (Array.replicate n nat)) id1
    unless a != d do throwError "unequal function accepted"
