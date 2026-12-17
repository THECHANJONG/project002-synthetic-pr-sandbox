"""Isolated public-sandbox proof: real pinned local model generates a code candidate.

No remote code writes, PR creation, merge, or execution of generated source.
A success is a model-inference proof only, NOT autonomous developer E2E.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re

REPOSITORY = "THECHANJONG/project002-synthetic-pr-sandbox"
BRANCH = "refs/heads/foundation/phase1-local-model-proof-20261106"
MODEL_ID = "Qwen/Qwen2.5-Coder-0.5B-Instruct"
MODEL_REVISION = "ea3f2471cf1b1f0db85067f1ef93848e38e88c25"
SHA = re.compile(r"[0-9a-f]{40}\Z")
PROMPT = (
    "Output exactly two lines of Python source, without Markdown. "
    "Line 1 defines remainder_numbers(left, right), without type annotations. "
    "Line 2 returns the Python integer remainder of left divided by right. "
    "The function body must contain exactly one return statement. "
    "Do not add a docstring, assignment, if statement, exception handler, "
    "zero-divisor check, comment or example. Python already raises ZeroDivisionError."
)


MAX_NEW_TOKENS = 96
GRAMMAR_OPERANDS = ("left", "right", "0", "1")
GRAMMAR_OPERATORS = ("+", "-", "*", "/", "//", "%", "**")
GRAMMAR_SCOPE = "bounded_binary_expression_v1"


class ProbeBlocked(ValueError):
    def __init__(self, reason, *, diagnostics=None):
        super().__init__(reason)
        self.diagnostics = dict(diagnostics or {})


def grammar_sources():
    """Finite syntax only: all operand pairs and operators are admitted.

    This is a constrained selection experiment, not free-form code generation.
    No expected operator, operand order, or test result is used to prune it.
    """
    return tuple(
        f"def remainder_numbers(left, right):\n    return {left} {op} {right}"
        for left in GRAMMAR_OPERANDS
        for op in GRAMMAR_OPERATORS
        for right in GRAMMAR_OPERANDS
    )


class TokenGrammar:
    """Trie of exact tokenizer encodings, with EOS only at a full production."""
    def __init__(self, tokenizer):
        self.tokenizer = tokenizer
        self.eos = tokenizer.eos_token_id
        if type(self.eos) is not int or self.eos < 0:
            raise ProbeBlocked("grammar requires one valid EOS token")
        special = set(tokenizer.all_special_ids) | {self.eos}
        self.transitions = {}
        self.complete = set()
        self.sources = set(grammar_sources())
        encodings = set()
        for source in sorted(self.sources):
            ids = tuple(tokenizer.encode(source, add_special_tokens=False))
            if (not ids or len(ids) + 1 > MAX_NEW_TOKENS
                    or any(type(i) is not int or i < 0 or i in special for i in ids)
                    or ids in encodings
                    or self.decode(ids) != source):
                raise ProbeBlocked("grammar tokenizer roundtrip or token budget invalid")
            encodings.add(ids)
            for index, token in enumerate(ids):
                self.transitions.setdefault(ids[:index], set()).add(token)
            self.complete.add(ids)
        for ids in self.complete:
            self.transitions.setdefault(ids, set()).add(self.eos)

    def decode(self, ids):
        return self.tokenizer.decode(list(ids), skip_special_tokens=False,
                                     clean_up_tokenization_spaces=False)

    def allowed(self, prefix):
        allowed = self.transitions.get(tuple(prefix))
        if not allowed:
            raise ProbeBlocked("grammar prefix invalid", diagnostics={
                "generated_token_count": len(prefix),
                "termination_reason": "invalid_prefix",
            })
        return sorted(allowed)

    def validate_output(self, tokens):
        ids = tuple(tokens)
        termination = ("eos" if ids and ids[-1] == self.eos else
                       "token_limit" if len(ids) >= MAX_NEW_TOKENS else "other_stop")
        diagnostic = {"generated_token_count": len(ids),
                      "termination_reason": termination}
        if termination != "eos" or ids[:-1] not in self.complete:
            raise ProbeBlocked("grammar output incomplete or invalid", diagnostics=diagnostic)
        raw = self.decode(ids[:-1])
        if raw not in self.sources:
            raise ProbeBlocked("grammar decoded output invalid", diagnostics=diagnostic)
        return raw, diagnostic


def validate_environment(env):
    if env.get("GITHUB_REPOSITORY") != REPOSITORY or env.get("GITHUB_REF") != BRANCH:
        raise ProbeBlocked("wrong repository or branch")
    head = env.get("EXPECTED_HEAD")
    if type(head) is not str or not SHA.fullmatch(head):
        raise ProbeBlocked("missing exact HEAD")
    if env.get("CHECKED_OUT_HEAD") != head:
        raise ProbeBlocked("checkout SHA mismatch")
    if env.get("GITHUB_EVENT_NAME") != "push":
        raise ProbeBlocked("unsupported event")
    if not re.fullmatch(r"[1-9][0-9]*", env.get("GITHUB_RUN_ID", "")):
        raise ProbeBlocked("invalid Actions run ID")
    if not re.fullmatch(r"[1-9][0-9]*", env.get("GITHUB_RUN_ATTEMPT", "")):
        raise ProbeBlocked("invalid Actions run attempt")
    return head


def normalize_candidate(raw):
    """Parse and inspect model output statically. Never import or execute it."""
    if type(raw) is not str or not raw.strip() or len(raw.encode("utf-8")) > 4096:
        raise ProbeBlocked("missing or oversized generated output")
    candidate = raw.strip()
    fence = chr(96) * 3
    if candidate.startswith(fence) and candidate.endswith(fence):
        lines = candidate.splitlines()
        if len(lines) >= 3 and lines[0] in (fence, fence + "python") and lines[-1] == fence:
            candidate = "\n".join(lines[1:-1]).strip()
    try:
        tree = ast.parse(candidate, mode="exec")
    except (SyntaxError, ValueError, RecursionError) as exc:
        # No source, exception message, or parser text in logs.
        diagnostic = {"syntax_error_type": type(exc).__name__}
        if isinstance(exc, SyntaxError):
            diagnostic["syntax_error_line"] = exc.lineno
            diagnostic["syntax_error_offset"] = exc.offset
        raise ProbeBlocked("generated Python syntax invalid", diagnostics=diagnostic) from None
    if len(tree.body) != 1 or type(tree.body[0]) is not ast.FunctionDef:
        raise ProbeBlocked("model must produce one function only")
    fn = tree.body[0]
    if fn.name not in ("add_numbers", "subtract_numbers", "multiply_numbers", "remainder_numbers") or fn.decorator_list or getattr(fn, "type_params", []):
        raise ProbeBlocked("wrong function identity")
    args = fn.args
    if (len(args.args) != 2 or [a.arg for a in args.args] != ["left", "right"]
            or args.posonlyargs or args.kwonlyargs or args.defaults or args.kw_defaults
            or args.vararg is not None or args.kwarg is not None
            or any(a.annotation is not None for a in args.args)
            or fn.returns is not None):
        raise ProbeBlocked("wrong function parameters")
    if len(fn.body) != 1 or type(fn.body[0]) is not ast.Return:
        # Structural diagnostics only; never echo untrusted generated source.
        kinds = ",".join(type(stmt).__name__ for stmt in fn.body[:8])
        raise ProbeBlocked(f"unexpected generated statements: count={len(fn.body)}; types={kinds}")
    value = fn.body[0].value
    if not (type(value) is ast.BinOp
            and type(value.op) is ({"add_numbers": ast.Add, "subtract_numbers": ast.Sub, "multiply_numbers": ast.Mult, "remainder_numbers": ast.Mod}[fn.name])
            and type(value.left) is ast.Name and value.left.id == "left"
            and type(value.right) is ast.Name and value.right.id == "right"):
        raise ProbeBlocked("wrong generated behavior")
    return candidate + "\n"


def run_probe(env, output_dir, inference):
    head = validate_environment(env)
    target = Path(output_dir)
    if target.exists():
        raise ProbeBlocked("output directory already exists")
    generated, observed = inference(PROMPT)
    if (type(observed) is not dict or observed.get("model_revision") != MODEL_REVISION
            or observed.get("model_loaded_and_generated") is not True
            or type(observed.get("generated_token_count")) is not int
            or not 0 < observed["generated_token_count"] <= MAX_NEW_TOKENS
            or observed.get("termination_reason") != "eos"
            or observed.get("grammar_scope") != GRAMMAR_SCOPE):
        raise ProbeBlocked("actual inference not observed")
    diagnostic = {"generated_token_count": observed["generated_token_count"],
                  "termination_reason": observed["termination_reason"]}
    try:
        code = normalize_candidate(generated)
        if ast.parse(code).body[0].name != "remainder_numbers":
            raise ProbeBlocked("wrong task identity")
        if generated not in grammar_sources():
            raise ProbeBlocked("generated output outside grammar")
    except ProbeBlocked as exc:
        raise ProbeBlocked(str(exc), diagnostics={
            **diagnostic, **exc.diagnostics,
        }) from None
    receipt = {
        "proof_scope": "LOCAL_MODEL_GENERATION_STATIC_CHECK_ONLY",
        "task_id": "phase1-remainder-20261201",
        "recovery_revision": "R1C",
        "prior_failed_actions_run_id": 46836979896,
        "prior_failed_actions_run_attempt": 1,
        "repository": REPOSITORY,
        "head_sha": head,
        "actions_run_id": int(env["GITHUB_RUN_ID"]),
        "actions_run_attempt": int(env["GITHUB_RUN_ATTEMPT"]),
        "model_id": MODEL_ID,
        "model_revision": MODEL_REVISION,
        "prompt_sha256": hashlib.sha256(PROMPT.encode()).hexdigest(),
        "candidate_sha256": hashlib.sha256(code.encode()).hexdigest(),
        "candidate_bytes": len(code.encode()),
        "generated_tokens": observed["generated_token_count"],
        "termination_reason": observed["termination_reason"],
        "grammar_scope": GRAMMAR_SCOPE,
        "grammar_compliance": "PASS",
        "semantic_ast_check": "PASS",
        "free_form_problem_solving": "NOT_PROVEN",
        "github_writes": False,
        "pr_created": False,
        "merged": False,
        "scheduler_invocation_attestation": "UNAVAILABLE",
        "autonomous_development_e2e": "NOT_PROVEN",
    }
    target.mkdir(parents=True)
    (target / "candidate.py").write_text(code, encoding="utf-8")
    (target / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    return receipt


def local_inference(prompt):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(MODEL_ID, revision=MODEL_REVISION,
                                               trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_ID, revision=MODEL_REVISION, torch_dtype=torch.float32,
        trust_remote_code=False,
    )
    model.eval()
    messages = [{"role": "system", "content": "Return valid Python code only."},
                {"role": "user", "content": prompt}]
    inputs = tokenizer.apply_chat_template(messages, add_generation_prompt=True,
                                           return_tensors="pt")
    attention_mask = torch.ones_like(inputs)
    grammar = TokenGrammar(tokenizer)
    prompt_length = inputs.shape[-1]

    def allowed_tokens(batch_id, input_ids):
        if batch_id != 0:
            raise ProbeBlocked("unexpected generation batch")
        # Ignore every token in the prompt; constrain only the new response.
        return grammar.allowed(input_ids[prompt_length:].tolist())

    with torch.inference_mode():
        output = model.generate(inputs, attention_mask=attention_mask, do_sample=False,
                                max_new_tokens=MAX_NEW_TOKENS,
                                eos_token_id=grammar.eos, pad_token_id=grammar.eos,
                                prefix_allowed_tokens_fn=allowed_tokens)
    generated, diagnostic = grammar.validate_output(output[0][prompt_length:].tolist())
    return generated, {
        "model_revision": MODEL_REVISION,
        "model_loaded_and_generated": True,
        "grammar_scope": GRAMMAR_SCOPE,
        **diagnostic,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    try:
        receipt = run_probe(os.environ, args.output_dir, local_inference)
    except ProbeBlocked as exc:
        print(json.dumps({"status": "FAIL_CLOSED", "reason": str(exc), **exc.diagnostics}))
        return 3
    print("LOCAL_MODEL_CODE_GENERATED=" + json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
