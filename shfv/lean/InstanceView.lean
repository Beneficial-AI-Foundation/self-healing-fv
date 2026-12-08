/- InstanceView: how a statement reads with its instance arguments erased, for the report's statement
   tiers (shfv/statement_tiers.py; DESIGN.md §4.7). Display only: it sorts the audit's statement
   changes by how closely a reviewer needs to read them, and never decides an outcome. The gate does
   not run it, and nothing here is trusted.

   `canonDump` and `moduleOf` are copied unchanged from gates/StmtCanon.lean, which is vendored from
   auto_verify_dalek (https://github.com/Beneficial-AI-Foundation/auto_verify_dalek), file
   harness/gates/StmtCanon.lean at commit 32ed856f4589a1cdfcdad6406849096b331e2711, by Liao (GitHub
   Zhang-Liao), under the MIT License:

   Copyright (c) 2025 curve25519-dalek-verify contributors

   Permission is hereby granted, free of charge, to any person obtaining a copy of this software
   and associated documentation files (the "Software"), to deal in the Software without
   restriction, including without limitation the rights to use, copy, modify, merge, publish,
   distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
   Software is furnished to do so, subject to the following conditions:

   The above copyright notice and this permission notice shall be included in all copies or
   substantial portions of the Software.

   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
   BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
   NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
   DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

Usage (needs the package's LEAN_PATH, so always via `lake env`, in a tree that is built):

    lake env lean --run InstanceView.lean --import A,B --names names.txt

`names.txt` holds one declaration name per line, as StmtCanon writes it (`toString`); each is looked
up among the constants of the imported modules. Emits one JSON line per name:

    {"name", "canon", "canon_noinst", "type_consts"}   or   {"name", "error"}

  - `canon`: the type as `canonDump` writes it, the same string as the gate's snapshot, so the
    caller can check that this tree elaborates the statement as the snapshot did;
  - `canon_noinst`: the same with every instance argument erased that is built only from
    instances Lean, Std, Batteries or Mathlib register and from the statement's own instance
    hypotheses (`canonNoInst`), each erased argument written `(inst leaves…)`;
  - `type_consts`: `[constant, module]` for every constant of the type, sorted.
-/
import Lean
import Std.Data.HashMap
import Std.Data.HashSet
open Lean Meta

def moduleOf (env : Environment) (n : Name) : String :=
  match env.getModuleIdxFor? n with
  | some idx => toString env.header.moduleNames[idx.toNat]!
  | none => "<local>"

/-- Canonical dump: α-invariant (binder names dropped), mdata-transparent. -/
partial def canonDump : Expr → String
  | .bvar i        => s!"(b{i})"
  | .fvar id       => s!"(fv {id.name})"
  | .mvar id       => s!"(mv {id.name})"
  | .sort u        => s!"(s {u})"
  | .const n us    => s!"(c {n} {us})"
  | .app f a       => s!"(a {canonDump f} {canonDump a})"
  | .lam _ t b _   => s!"(l {canonDump t} {canonDump b})"
  | .forallE _ t b _ => s!"(p {canonDump t} {canonDump b})"
  | .letE _ t v b _  => s!"(z {canonDump t} {canonDump v} {canonDump b})"
  | .lit (.natVal v) => s!"(ln {v})"
  | .lit (.strVal v) => s!"(ls {v})"
  | .mdata _ b     => canonDump b
  | .proj s i b    => s!"(j {s} {i} {canonDump b})"

/-- The registered instances and classes of the imported modules (`importedInstances`). -/
structure Insts where
  insts : Std.HashSet Name
  classes : Std.HashSet Name

/-- The instance binders of constant `n`'s type, in order, as far as its type is written as a chain
    of `∀`s: instance-implicit ones, and any other whose type is a registered class (a class's
    projections, such as `Algebra.algebraMap`, take the class's own instance parameters as plain
    implicits). Positions past the written chain count as not instance binders, so their arguments
    are kept: erasing less only shows more. -/
def instBinders (env : Environment) (I : Insts) (n : Name) : Array Bool := Id.run do
  let some ci := env.find? n | return #[]
  let mut t := ci.type
  let mut out : Array Bool := #[]
  while true do
    match t with
    | .forallE _ d b bi =>
      let cls := match d.consumeMData.getAppFn with
        | .const c _ => I.classes.contains c
        | _ => false
      out := out.push (bi.isInstImplicit || cls); t := b
    | .mdata _ b => t := b
    | _ => break
  return out

/-- A term with no binder, `let`, projection, metavariable or constructor: a type such as
    `Polynomial F`, or a numeral. Its constants are still listed in `type_consts`. -/
partial def plainTerm (env : Environment) : Expr → Bool
  | .app f a => plainTerm env f && plainTerm env a
  | .mdata _ b => plainTerm env b
  | .const n _ => !(env.find? n matches some (.ctorInfo _))
  | .fvar _ | .bvar _ | .sort _ | .lit _ => true
  | _ => false

/-- An instance argument built only from registered instances (`insts`) and the statement's own
    instance hypotheses: it is a bound variable (`[inst : Field F]`), or its head is a registered
    instance whose arguments in instance positions are again such terms and whose other arguments
    are `plainTerm`s. A structure built in place (`⟨fun a b => b ≤ a⟩`, `Add.mk Nat.mul`), a
    definition that is not an instance, a lambda or a projection is not: it can mean anything while
    printing the same, so it is never erased. -/
partial def instanceBuilt (env : Environment) (I : Insts) : Expr → Bool
  | .mdata _ b => instanceBuilt env I b
  | .bvar _ | .fvar _ => true
  | e => match e.getAppFn with
    | .const n _ =>
      let bs := instBinders env I n
      I.insts.contains n && (e.getAppArgs.mapIdx fun i a =>
        if bs.getD i false then instanceBuilt env I a else plainTerm env a).all id
    | _ => false

/-- Where an instance registration counts: the upstream libraries, whose registrations a toolchain
    or dependency bump moves. -/
def upstreamRoots : List Name := [`Init, `Std, `Lean, `Batteries, `Mathlib]

/-- Every constant an upstream module (`upstreamRoots`, outside the roots of the project's
    `modules`) registers as an instance (global or scoped), and every class, read from the modules'
    own extension entries: the extensions' state is not loaded by `importModules` here, so
    `Meta.isInstanceCore` and `isClass` would say no to all. A registration made anywhere else (a
    project's `attribute [instance] Ord.opposite`, a dependency such as Aeneas) does not count, nor
    does a `local instance` (not exported): an argument built from it is never erased. -/
def importedInstances (env : Environment) (modules : Array Name) : Insts := Id.run do
  let projectRoots := modules.map Name.getRoot
  let mut out : Std.HashSet Name := {}
  let mut cls : Std.HashSet Name := {}
  for i in [0:env.header.moduleNames.size] do
    let root := env.header.moduleNames[i]!.getRoot
    if upstreamRoots.contains root && !projectRoots.contains root then
      for e in Meta.instanceExtension.ext.getModuleEntries env i do
        let n? := match e with
          | .global x => x.globalName?
          | .scoped _ x => x.globalName?
        if let some n := n? then out := out.insert n
    for c in classExtension.getModuleEntries env i do
      cls := cls.insert c.name
  return { insts := out, classes := cls }

/-- The binders of constant `n`'s type whose type is a sort (`{R : Type u}`): type arguments,
    which the instance's own type pins, as far as the type is written as a chain of `∀`s. -/
def typeBinders (env : Environment) (n : Name) : Array Bool := Id.run do
  let some ci := env.find? n | return #[]
  let mut t := ci.type
  let mut out : Array Bool := #[]
  while true do
    match t with
    | .forallE _ d b _ => out := out.push (d.consumeMData matches .sort _); t := b
    | .mdata _ b => t := b
    | _ => break
  return out

/-- The bound variables and literals a term mentions, as `canonDump` writes them, every
    occurrence in order. -/
partial def localsOf : Expr → Array String
  | .app f a => localsOf f ++ localsOf a
  | .mdata _ b => localsOf b
  | e@(.bvar _) | e@(.fvar _) | e@(.lit _) => #[canonDump e]
  | _ => #[]

/-- What an `instanceBuilt` argument rests on besides constants (which `type_consts` lists), every
    occurrence in order: the statement's instance hypotheses where they fill an instance position,
    and the bound variables and literals of every other argument except type arguments. Order and
    repeats count: `instInhabitedProd i1 i2` and `instInhabitedProd i2 i1` must not erase alike.
    Type arguments are left out, since the instance's type pins them and a longer route mentions
    them more often. -/
partial def instLeaves (env : Environment) (I : Insts) : Expr → Array String
  | .mdata _ b => instLeaves env I b
  | e@(.bvar _) | e@(.fvar _) => #[canonDump e]
  | e => match e.getAppFn with
    | .const n _ =>
      let bs := instBinders env I n
      let ts := typeBinders env n
      (e.getAppArgs.mapIdx fun i a =>
        if bs.getD i false then instLeaves env I a
        else if ts.getD i false then #[]
        else localsOf a).foldl (· ++ ·) #[]
    | _ => localsOf e

/-- `canonDump` with every argument in an instance position (`instBinders`) of a constant replaced by
    `(inst …)` when it is `instanceBuilt`. The marker keeps what the argument rests on
    (`instLeaves`: `(inst (b7))`), so which of the statement's own hypotheses (or which numbers) it
    uses still counts. Two statements that differ only in which upstream instances elaborated give
    the same string (a Mathlib bump that builds `Polynomial`'s ring structure through
    `AddMonoidAlgebra`). -/
partial def canonNoInst (env : Environment) (I : Insts) : Expr → String
  | e@(.app ..) => Id.run do
    let f := e.getAppFn
    let args := e.getAppArgs
    let inst := match f with
      | .const n _ => instBinders env I n
      | _ => #[]
    let mut out := canonNoInst env I f
    for i in [0:args.size] do
      let a := args[i]!
      out := if inst.getD i false && instanceBuilt env I a then
          s!"(a {out} (inst{String.join ((instLeaves env I a).toList.map (" " ++ ·))}))"
        else s!"(a {out} {canonNoInst env I a})"
    return out
  | .lam _ t b _   => s!"(l {canonNoInst env I t} {canonNoInst env I b})"
  | .forallE _ t b _ => s!"(p {canonNoInst env I t} {canonNoInst env I b})"
  | .letE _ t v b _  => s!"(z {canonNoInst env I t} {canonNoInst env I v} {canonNoInst env I b})"
  | .mdata _ b     => canonNoInst env I b
  | .proj s i b    => s!"(j {s} {i} {canonNoInst env I b})"
  | e              => canonDump e

def splitNames (s : String) : Array Name :=
  ((s.splitOn ",").filter (· ≠ "")).toArray.map String.toName

unsafe def main (args : List String) : IO Unit := do
  initSearchPath (← findSysroot)
  let mut imports : Array Name := #[]
  let mut namesFile : Option String := none
  let mut rest := args
  while true do
    match rest with
    | "--import" :: v :: r => imports := imports ++ splitNames v; rest := r
    | "--names" :: v :: r => namesFile := some v; rest := r
    | [] => break
    | a :: _ => throw <| IO.userError s!"unexpected argument {a}"
  if imports.isEmpty then throw <| IO.userError "--import is required"
  let some nf := namesFile | throw <| IO.userError "--names is required"
  let wanted := ((← IO.FS.readFile nf).splitOn "\n").filter (· ≠ "")
  let env ← importModules (imports.map fun m => {module := m}) {} (trustLevel := 1024)
  let insts := importedInstances env imports
  -- Names by their printed form, over the imported project modules' own constants: a name with
  -- `«»` in it does not survive `String.toName`.
  let projectRoots := imports.map Name.getRoot
  let mut byString : Std.HashMap String Name := {}
  for i in [0:env.header.moduleNames.size] do
    if projectRoots.contains env.header.moduleNames[i]!.getRoot then
      for n in env.header.moduleData[i]!.constNames do
        byString := byString.insert (toString n) n
  for s in wanted do
    let j := match byString.get? s >>= env.find? with
      | none => Json.mkObj [("name", s), ("error", "not found")]
      | some ci =>
        let consts : Array (String × String) := (ci.type.getUsedConstants.map fun n => (toString n, moduleOf env n)).qsort
          (fun a b => a.1 < b.1)
        Json.mkObj [("name", s), ("canon", canonDump ci.type), ("canon_noinst", canonNoInst env insts ci.type),
                    ("type_consts", toJson (consts.map fun (p : String × String) => #[p.1, p.2]))]
    IO.println j.compress
