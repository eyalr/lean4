module

public meta import Lean.Elab.Command

/-! Check that the kernel's C++ exception boundary preserves the exception
constructor, offending expression, and local context for failed checks
and declaration insertions. -/

open Lean

private axiom boundaryMarker : Nat

run_cmd Lean.Elab.Command.liftCoreM do
  let env ← getEnv
  let some marker := env.find? ``boundaryMarker
    | throwError "test environment is missing the boundary marker"
  let nat := mkConst ``Nat
  let bool := mkConst ``Bool
  let falseExpr := mkConst ``Bool.false
  let id : FVarId := ⟨`boundaryLocal⟩
  let localContext := LocalContext.empty.mkLocalDecl id `boundaryLocal nat
  let localExpr := mkFVar id
  let checkEnv (reported : Kernel.Environment) : CoreM Unit := do
    unless reported.find? ``boundaryMarker == some marker do
      throwError "kernel exception lost a declaration from the environment"
  let checkContext (reported : LocalContext) : CoreM Unit := do
    let some decl := reported.find? id | throwError "kernel exception lost a local declaration"
    unless decl.userName == `boundaryLocal && decl.type == nat do
      throwError "kernel exception changed the local declaration"

  let badProjection := mkProj ``Prod 0 localExpr
  let .error (.invalidProj env' lctx' projection) := Kernel.check env localContext badProjection
    | throwError "expected invalidProj"
  checkEnv env'
  checkContext lctx'
  unless projection == badProjection do throwError "invalidProj lost the projection"

  let badFunction := mkApp localExpr localExpr
  let .error (.funExpected env' lctx' fn) := Kernel.check env localContext badFunction
    | throwError "expected funExpected"
  checkEnv env'
  checkContext lctx'
  unless fn == badFunction do throwError "funExpected lost the application"

  let badDomain := mkForall `param .default localExpr nat
  let .error (.typeExpected env' lctx' type) := Kernel.check env localContext badDomain
    | throwError "expected typeExpected"
  checkEnv env'
  checkContext lctx'
  unless type == localExpr do throwError "typeExpected lost the domain"

  let badLet := mkLet `binding nat falseExpr localExpr false
  let .error (.letTypeMismatch env' lctx' id' given expected) := Kernel.check env localContext badLet
    | throwError "expected letTypeMismatch"
  checkEnv env'
  checkContext lctx'
  unless id' == `binding && given == bool && expected == nat do
    throwError "letTypeMismatch lost the binding or its types"

  let badApp := mkApp (mkConst ``Nat.succ) falseExpr
  let .error (.appTypeMismatch env' lctx' app fnTy argTy) := Kernel.check env localContext badApp
    | throwError "expected appTypeMismatch"
  checkEnv env'
  checkContext lctx'
  unless app == badApp && fnTy.isForall && fnTy.bindingDomain! == nat &&
      fnTy.bindingBody! == nat && argTy == bool do
    throwError "appTypeMismatch lost the application or its types"

  let missing := `boundaryTestMissingConstant
  let .error (.unknownConstant env' name) := Kernel.check env localContext (mkConst missing)
    | throwError "expected unknownConstant"
  checkEnv env'
  unless name == missing do throwError "unknownConstant lost the constant name"

  let .error (.other message) := Kernel.check env localContext (mkMVar ⟨`boundaryMeta⟩)
    | throwError "expected other for a metavariable"
  unless message == "kernel type checker does not support meta variables" do
    throwError "other lost the kernel exception message"

  let base := env.toKernelEnv
  let declName := `kernelExceptionPayloadsDeclaration
  let defn (value : Expr) : DefinitionVal := {
    name := declName
    levelParams := []
    type := nat
    value
    hints := .opaque
    safety := .safe
  }
  let value := mkApp (mkConst ``Nat.succ) (mkRawNatLit 0)
  let .ok added := base.addDeclCore 0 0 (.defnDecl (defn value)) none
    | throwError "expected the well-typed declaration to be added"
  unless (added.find? declName).any (·.type == nat) && (base.find? declName).isNone do
    throwError "declaration insertion returned the wrong environment"

  let .error (.appTypeMismatch env' lctx' app fnTy argTy) :=
    base.addDeclCore 0 0 (.defnDecl (defn badApp)) none
    | throwError "expected appTypeMismatch during declaration insertion"
  checkEnv env'
  unless (lctx'.find? id).isNone && app == badApp && fnTy.isForall &&
      fnTy.bindingDomain! == nat && fnTy.bindingBody! == nat && argTy == bool do
    throwError "declaration insertion lost the application mismatch payload"

  let .error (.declTypeMismatch env' (.defnDecl reported) givenType) :=
    base.addDeclCore 0 0 (.defnDecl (defn falseExpr)) none
    | throwError "expected declTypeMismatch during declaration insertion"
  checkEnv env'
  unless reported.name == declName && reported.type == nat &&
      reported.value == falseExpr && givenType == bool do
    throwError "declaration insertion lost the declaration mismatch payload"
