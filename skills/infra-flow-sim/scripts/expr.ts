export type Scalar = number | boolean | string;

type Token =
  | { kind: "num"; value: number }
  | { kind: "str"; value: string }
  | { kind: "id"; value: string }
  | { kind: "op"; value: string };

type Node =
  | { t: "lit"; v: Scalar }
  | { t: "id"; name: string }
  | { t: "un"; op: string; a: Node }
  | { t: "bin"; op: string; a: Node; b: Node }
  | { t: "cond"; c: Node; a: Node; b: Node }
  | { t: "call"; fn: string; args: Node[] };

const OPERATORS = ["&&", "||", "<=", ">=", "==", "!=", "<", ">", "+", "-", "*", "/", "%", "!", "(", ")", "?", ":", ","];

const FUNCTIONS: Record<string, (args: number[]) => number> = {
  min: (a) => Math.min(...a),
  max: (a) => Math.max(...a),
  ceil: (a) => Math.ceil(a[0] ?? 0),
  floor: (a) => Math.floor(a[0] ?? 0),
  round: (a) => Math.round(a[0] ?? 0),
  abs: (a) => Math.abs(a[0] ?? 0),
};

const PRECEDENCE: Record<string, number> = {
  "||": 1,
  "&&": 2,
  "==": 3,
  "!=": 3,
  "<": 4,
  "<=": 4,
  ">": 4,
  ">=": 4,
  "+": 5,
  "-": 5,
  "*": 6,
  "/": 6,
  "%": 6,
};

export class ExprError extends Error {}

function tokenize(source: string): Token[] {
  const tokens: Token[] = [];
  let i = 0;
  while (i < source.length) {
    const ch = source[i] ?? "";
    if (/\s/.test(ch)) {
      i++;
      continue;
    }
    const num = /^(\d+\.?\d*(?:e[+-]?\d+)?|\.\d+(?:e[+-]?\d+)?)/i.exec(source.slice(i));
    if (num) {
      tokens.push({ kind: "num", value: Number(num[0]) });
      i += num[0].length;
      continue;
    }
    if (ch === "'") {
      const end = source.indexOf("'", i + 1);
      if (end < 0) throw new ExprError(`unterminated string in "${source}"`);
      tokens.push({ kind: "str", value: source.slice(i + 1, end) });
      i = end + 1;
      continue;
    }
    const id = /^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*/.exec(source.slice(i));
    if (id) {
      tokens.push({ kind: "id", value: id[0] });
      i += id[0].length;
      continue;
    }
    const op = OPERATORS.find((candidate) => source.startsWith(candidate, i));
    if (!op) throw new ExprError(`unexpected "${ch}" in "${source}"`);
    tokens.push({ kind: "op", value: op });
    i += op.length;
  }
  return tokens;
}

class Parser {
  private pos = 0;
  constructor(
    private readonly tokens: Token[],
    private readonly source: string,
  ) {}

  parse(): Node {
    const node = this.ternary();
    if (this.pos < this.tokens.length) throw new ExprError(`unexpected token in "${this.source}"`);
    return node;
  }

  private peekOp(value: string): boolean {
    const token = this.tokens[this.pos];
    return token?.kind === "op" && token.value === value;
  }

  private expectOp(value: string): void {
    if (!this.peekOp(value)) throw new ExprError(`expected "${value}" in "${this.source}"`);
    this.pos++;
  }

  private ternary(): Node {
    const c = this.binary(1);
    if (this.peekOp("?")) {
      this.pos++;
      const a = this.ternary();
      this.expectOp(":");
      const b = this.ternary();
      return { t: "cond", c, a, b };
    }
    return c;
  }

  private binary(minPrec: number): Node {
    let left = this.unary();
    for (;;) {
      const token = this.tokens[this.pos];
      if (token?.kind !== "op") return left;
      const prec = PRECEDENCE[token.value];
      if (prec === undefined || prec < minPrec) return left;
      this.pos++;
      const right = this.binary(prec + 1);
      left = { t: "bin", op: token.value, a: left, b: right };
    }
  }

  private unary(): Node {
    if (this.peekOp("-") || this.peekOp("!")) {
      const token = this.tokens[this.pos++];
      return { t: "un", op: token?.kind === "op" ? token.value : "-", a: this.unary() };
    }
    return this.primary();
  }

  private primary(): Node {
    const token = this.tokens[this.pos++];
    if (!token) throw new ExprError(`unexpected end of "${this.source}"`);
    if (token.kind === "num" || token.kind === "str") return { t: "lit", v: token.value };
    if (token.kind === "id") {
      if (token.value === "true" || token.value === "false") return { t: "lit", v: token.value === "true" };
      if (this.peekOp("(")) {
        this.pos++;
        const args: Node[] = [];
        if (!this.peekOp(")")) {
          args.push(this.ternary());
          while (this.peekOp(",")) {
            this.pos++;
            args.push(this.ternary());
          }
        }
        this.expectOp(")");
        if (!FUNCTIONS[token.value]) throw new ExprError(`unknown function "${token.value}"`);
        return { t: "call", fn: token.value, args };
      }
      return { t: "id", name: token.value };
    }
    if (token.value === "(") {
      const inner = this.ternary();
      this.expectOp(")");
      return inner;
    }
    throw new ExprError(`unexpected "${token.value}" in "${this.source}"`);
  }
}

function num(value: Scalar, source: string): number {
  if (typeof value === "number") return value;
  if (typeof value === "boolean") return value ? 1 : 0;
  throw new ExprError(`"${value}" is not a number in "${source}"`);
}

function evaluate(node: Node, env: Record<string, Scalar>, source: string): Scalar {
  switch (node.t) {
    case "lit":
      return node.v;
    case "id": {
      const value = env[node.name];
      if (value === undefined) throw new ExprError(`unknown name "${node.name}" in "${source}"`);
      return value;
    }
    case "un": {
      const a = evaluate(node.a, env, source);
      return node.op === "!" ? !a : -num(a, source);
    }
    case "cond":
      return evaluate(node.c, env, source) ? evaluate(node.a, env, source) : evaluate(node.b, env, source);
    case "call":
      return (FUNCTIONS[node.fn] ?? (() => 0))(node.args.map((arg) => num(evaluate(arg, env, source), source)));
    case "bin": {
      if (node.op === "&&") return Boolean(evaluate(node.a, env, source)) && Boolean(evaluate(node.b, env, source));
      if (node.op === "||") return Boolean(evaluate(node.a, env, source)) || Boolean(evaluate(node.b, env, source));
      const a = evaluate(node.a, env, source);
      const b = evaluate(node.b, env, source);
      if (node.op === "==") return a === b;
      if (node.op === "!=") return a !== b;
      const x = num(a, source);
      const y = num(b, source);
      switch (node.op) {
        case "<":
          return x < y;
        case "<=":
          return x <= y;
        case ">":
          return x > y;
        case ">=":
          return x >= y;
        case "+":
          return x + y;
        case "-":
          return x - y;
        case "*":
          return x * y;
        case "/":
          return x / y;
        default:
          return x % y;
      }
    }
  }
}

export function evalExpr(source: string, env: Record<string, Scalar>): Scalar {
  return evaluate(new Parser(tokenize(source), source).parse(), env, source);
}
