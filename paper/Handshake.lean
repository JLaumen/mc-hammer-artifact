import MCHammer.ModelCheck

/-! # The paper's running example

Listings 1 and 2 of `paper.tex`, verbatim. To check them, run `lake lean ../paper/Handshake.lean` in `mc-hammer/`. -/

open MCHammer Smv

def handshake : Program := smv {
  MODULE main
  VAR
    a : 0..255;  b : 0..255;          -- the operands of a request
    go : boolean;  tick : boolean;    -- client sends, server answers
    n : 0..2;  e0 : 0..65025;  e1 : 0..65025;  -- client's queue
    m : 0..2;  r0 : 0..65025;  r1 : 0..65025;  -- server's queue
  DEFINE
    send := go & n < 2;
    answer := tick & m > 0;
  ASSIGN
    init(n) := 0;  init(m) := 0;
    next(n) := case send & !answer : n + 1;
                    answer & !send : n - 1;  TRUE : n;  esac;
    next(e0) := case answer & n = 2 : e1;  answer | n = 0 : a * b;
                     TRUE : e0;  esac;
    next(e1) := case n = 1 & !answer : a * b;  TRUE : e1;  esac;
    next(m) := case send & !answer : m + 1;
                    answer & !send : m - 1;  TRUE : m;  esac;
    next(r0) := case answer & m = 2 : r1;  answer | m = 0 : b * a;
                     TRUE : r0;  esac;
    next(r1) := case m = 1 & !answer : b * a;  TRUE : r1;  esac;
  INVARSPEC NAME checked := answer -> r0 = e0
  LTLSPEC NAME room := G (answer -> X (n < 2))
}

theorem handshake_correct : handshake.Correct := by
  mc_hammer

local infixl:70 " * " => Expr.bin BinOp.mul
local infix:50 " ≐ " => Expr.bin BinOp.eq

theorem handshake_correct' : handshake.Correct := by
  have comm : handshake.Invariant
      (handshake.var "a" * handshake.var "b" ≐
        handshake.var "b" * handshake.var "a") := by
    intro π i _
    simp [Program.var, Expr.holds, Expr.eval, BinOp.eval, Int.mul_comm]
  mc_hammer
