import Lean.Elab.Command

/-! Check kernel comparison of applications with a shared prefix, including
unequal arguments, distinct heads, and a failed shortcut followed by unfolding. -/

open Lean

opaque combineA : Nat → Nat → Nat → Nat
opaque combineB : Nat → Nat → Nat → Nat
def lastArg (_ _ x : Nat) : Nat := x
def aliasOne : Nat := 1

run_meta do
  let env ← getEnv
  let one := mkRawNatLit 1
  let two := mkRawNatLit 2
  let alias := mkConst ``aliasOne
  let f := mkConst ``combineA
  let g := mkConst ``combineB
  let shared := mkApp2 f one two
  let a := mkApp shared one
  let b := mkApp shared alias
  let c := mkApp shared two
  let last := mkConst ``lastArg
  let cases := [(a, b, true), (a, c, false),
    (a, mkApp3 f two two one, false), (a, mkApp3 g one two one, false),
    (a, mkApp3 f alias two alias, true),
    (mkApp3 last one two one, mkApp3 last two one alias, true),
    (mkApp3 last one two one, mkApp3 last one two two, false)]
  for (x, y, expected) in cases do
    for (lhs, rhs) in [(x, y), (y, x)] do
      unless (Kernel.isDefEq env {} lhs rhs).toOption == some expected do
        throwError "unexpected kernel result for {lhs} and {rhs}"
