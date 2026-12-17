"""Offline proof-contract tests; not a substitute for a real-model Actions run."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.phase1_local_model_probe import (
    BRANCH, MODEL_REVISION, ProbeBlocked, REPOSITORY,
    normalize_candidate, run_probe, validate_environment,
    GRAMMAR_SCOPE, GRAMMAR_OPERANDS, GRAMMAR_OPERATORS, MAX_NEW_TOKENS,
    PROMPT, TokenGrammar, grammar_sources,
)

GOOD_ENV = {
    "GITHUB_REPOSITORY": REPOSITORY,
    "GITHUB_REF": BRANCH,
    "GITHUB_EVENT_NAME": "push",
    "GITHUB_RUN_ID": "12345",
    "GITHUB_RUN_ATTEMPT": "1",
    "EXPECTED_HEAD": "a" * 40,
    "CHECKED_OUT_HEAD": "a" * 40,
}


def simulated_model(prompt):
    return "def remainder_numbers(left, right):\n    return left % right", {
        "model_revision": MODEL_REVISION,
        "model_loaded_and_generated": True,
        "generated_token_count": 20,
        "termination_reason": "eos",
        "grammar_scope": GRAMMAR_SCOPE,
    }


class CharacterTokenizer:
    # Offline stand-in: exact character encodings, distinct EOS/special IDs.
    eos_token_id = 1000
    all_special_ids = [1000, 1001]

    def encode(self, text, *, add_special_tokens):
        if add_special_tokens:
            raise AssertionError("special tokens not allowed in grammar")
        return list(map(ord, text))

    def decode(self, tokens, *, skip_special_tokens, clean_up_tokenization_spaces):
        if skip_special_tokens or clean_up_tokenization_spaces:
            raise AssertionError("grammar must decode losslessly")
        return "".join(map(chr, tokens))


class ProbeTests(unittest.TestCase):
    def test_valid_generated_code(self):
        self.assertEqual(
            normalize_candidate("def add_numbers(left, right):\n    return left + right"),
            "def add_numbers(left, right):\n    return left + right\n",
        )

    def test_fenced_generated_code(self):
        fence = chr(96) * 3
        self.assertTrue(normalize_candidate(
            fence + "python\ndef add_numbers(left, right):\n    return left + right\n" + fence
        ).startswith("def add_numbers"))

    def test_reject_unsafe_or_wrong_code(self):
        snippets = [
            "import os\ndef add_numbers(left,right):\n return left + right",
            "def add_numbers(left,right):\n import os\n return left + right",
            "def add_numbers(left,right):\n return left - right",
            "def remainder_numbers(left,right):\n return left * right",
            "def multiply_numbers(left,right):\n return left % right",
            "def remainder_numbers(left: __import__('os'),right):\n return left % right",
            "def add_numbers(left,right):\n return __import__('os').system('id')",
            "def different(left,right):\n return left + right",
            "def add_numbers(left,right):\n return left + right\nprint('extra')",
            "@staticmethod\ndef add_numbers(left,right):\n return left + right",
        ]
        for snippet in snippets:
            with self.subTest(snippet=snippet), self.assertRaises(ProbeBlocked):
                normalize_candidate(snippet)

    def test_exact_repo_branch_head_required(self):
        for field, value in [
            ("GITHUB_REPOSITORY", "other/repo"),
            ("GITHUB_REF", "refs/heads/main"),
            ("EXPECTED_HEAD", "main"),
            ("CHECKED_OUT_HEAD", "b" * 40),
            ("GITHUB_EVENT_NAME", "pull_request"),
        ]:
            with self.subTest(field=field), self.assertRaises(ProbeBlocked):
                validate_environment({**GOOD_ENV, field: value})

    def test_offline_receipt_never_claims_autonomous_development(self):
        with TemporaryDirectory() as root:
            directory = Path(root) / "proof"
            receipt = run_probe(GOOD_ENV, directory, simulated_model)
            self.assertEqual(json.loads((directory / "receipt.json").read_text()), receipt)
            self.assertFalse(receipt["github_writes"])
            self.assertFalse(receipt["pr_created"])
            self.assertEqual(receipt["autonomous_development_e2e"], "NOT_PROVEN")
            self.assertEqual(receipt["free_form_problem_solving"], "NOT_PROVEN")
            self.assertEqual(receipt["grammar_compliance"], "PASS")
            self.assertEqual(receipt["semantic_ast_check"], "PASS")
            self.assertEqual(receipt["actions_run_id"], 12345)
            self.assertEqual(receipt["actions_run_attempt"], 1)
            self.assertEqual(receipt["prior_failed_actions_run_id"], 46836979896)
            self.assertEqual(receipt["prior_failed_actions_run_attempt"], 1)
            self.assertEqual(receipt["recovery_revision"], "R1C")
            self.assertEqual(receipt["termination_reason"], "eos")

    def test_extra_statements_remain_rejected_with_structural_diagnostic(self):
        snippets = [
            ('def remainder_numbers(left, right):\n    "doc"\n    return left % right', "Expr,Return"),
            ("def remainder_numbers(left, right):\n    if right == 0:\n        raise ZeroDivisionError\n    return left % right", "If,Return"),
        ]
        for snippet, kinds in snippets:
            with self.subTest(kinds=kinds), self.assertRaisesRegex(
                ProbeBlocked, f"count=2; types={kinds}"
            ):
                normalize_candidate(snippet)

    def test_current_task_identity_required(self):
        with TemporaryDirectory() as root:
            with self.assertRaises(ProbeBlocked):
                run_probe(GOOD_ENV, Path(root) / "proof", lambda _: (
                    "def multiply_numbers(left, right):\n    return left * right\n",
                    {"model_revision": MODEL_REVISION, "model_loaded_and_generated": True,
                     "generated_token_count": 20, "termination_reason": "eos",
                     "grammar_scope": GRAMMAR_SCOPE},
                ))

    def test_valid_remainder_code(self):
        self.assertEqual(normalize_candidate("def remainder_numbers(left,right):\n return left % right"),
                         "def remainder_numbers(left,right):\n return left % right\n")

    def test_missing_inference_evidence_rejected(self):
        with TemporaryDirectory() as root:
            with self.assertRaises(ProbeBlocked):
                run_probe(GOOD_ENV, Path(root) / "proof", lambda _: ("", {}))

    def test_existing_output_path_rejected(self):
        with TemporaryDirectory() as root:
            with self.assertRaises(ProbeBlocked):
                run_probe(GOOD_ENV, root, simulated_model)


class GrammarTests(unittest.TestCase):
    def setUp(self):
        self.tokenizer = CharacterTokenizer()
        self.grammar = TokenGrammar(self.tokenizer)

    def encode(self, source):
        return self.tokenizer.encode(source, add_special_tokens=False)

    def test_every_production_is_reachable_with_eos(self):
        sources = grammar_sources()
        self.assertEqual(len(set(sources)), 112)
        for source in sources:
            ids = self.encode(source)
            for index, token in enumerate(ids):
                self.assertIn(token, self.grammar.allowed(ids[:index]))
            self.assertIn(self.grammar.eos, self.grammar.allowed(ids))
            raw, diag = self.grammar.validate_output(ids + [self.grammar.eos])
            self.assertEqual(raw, source)
            self.assertEqual(diag["generated_token_count"], len(ids) + 1)
            self.assertEqual(diag["termination_reason"], "eos")

    def test_syntax_does_not_force_answer(self):
        self.assertNotIn("%", PROMPT)
        prefix = self.encode("def remainder_numbers(left, right):\n    return left ")
        for op in GRAMMAR_OPERATORS:
            self.assertIn(ord(op[0]), self.grammar.allowed(prefix))
        for operand in GRAMMAR_OPERANDS:
            self.assertIn(ord(operand[0]), self.grammar.allowed(
                self.encode("def remainder_numbers(left, right):\n    return ")))
        # A syntax-valid wrong operator is preserved verbatim then rejected by AST.
        wrong = "def remainder_numbers(left, right):\n    return left + right"
        raw, diag = self.grammar.validate_output(self.encode(wrong) + [self.grammar.eos])
        self.assertEqual(raw, wrong)
        with self.assertRaisesRegex(ProbeBlocked, "wrong generated behavior"):
            normalize_candidate(raw)
        reversed_operands = "def remainder_numbers(left, right):\n    return right % left"
        raw, _ = self.grammar.validate_output(
            self.encode(reversed_operands) + [self.grammar.eos])
        with self.assertRaisesRegex(ProbeBlocked, "wrong generated behavior"):
            normalize_candidate(raw)

    def test_no_early_eos_or_extra_statement(self):
        partial = self.encode("def remainder_numbers(left, right):")
        self.assertNotIn(self.grammar.eos, self.grammar.allowed(partial))
        self.assertNotIn(1001, self.grammar.allowed(partial))
        good, _ = simulated_model(PROMPT)
        ids = self.encode(good)
        self.assertEqual(self.grammar.allowed(ids), [self.grammar.eos])
        for invalid in (partial + [self.grammar.eos], ids,
                        ids + self.encode("\npass") + [self.grammar.eos],
                        ids + [self.grammar.eos, self.grammar.eos]):
            with self.subTest(length=len(invalid)), self.assertRaises(ProbeBlocked):
                self.grammar.validate_output(invalid)

    def test_invalid_prefix_and_token_limit_diagnostics(self):
        with self.assertRaises(ProbeBlocked) as raised:
            self.grammar.allowed([ord("!")])
        self.assertEqual(raised.exception.diagnostics, {
            "generated_token_count": 1, "termination_reason": "invalid_prefix"})
        with self.assertRaises(ProbeBlocked) as raised:
            self.grammar.validate_output([ord("!")] * MAX_NEW_TOKENS)
        self.assertEqual(raised.exception.diagnostics, {
            "generated_token_count": MAX_NEW_TOKENS, "termination_reason": "token_limit"})

    def test_invalid_tokenizer_roundtrip_fail_closed(self):
        class BadTokenizer(CharacterTokenizer):
            def decode(self, *args, **kwargs):
                return "changed"
        with self.assertRaisesRegex(ProbeBlocked, "roundtrip"):
            TokenGrammar(BadTokenizer())

    def test_attempt_required_before_inference(self):
        for env in ({k: v for k, v in GOOD_ENV.items() if k != "GITHUB_RUN_ATTEMPT"},
                    *({**GOOD_ENV, "GITHUB_RUN_ATTEMPT": bad} for bad in ("0", "-1", "x", "01"))):
            with self.assertRaisesRegex(ProbeBlocked, "run attempt"):
                validate_environment(env)

    def test_syntax_diagnostic_does_not_echo_content(self):
        raw = "def remainder_numbers(left, right):\n    return PRIVATE_SENTINEL +"
        _, observed = simulated_model(PROMPT)
        with TemporaryDirectory() as root:
            target = Path(root) / "proof"
            with self.assertRaises(ProbeBlocked) as raised:
                run_probe(GOOD_ENV, target, lambda _: (raw, observed))
            diagnostic = raised.exception.diagnostics
            self.assertEqual(diagnostic["syntax_error_type"], "SyntaxError")
            self.assertEqual(diagnostic["syntax_error_line"], 2)
            self.assertIsInstance(diagnostic["syntax_error_offset"], int)
            self.assertEqual(diagnostic["generated_token_count"], 20)
            self.assertEqual(diagnostic["termination_reason"], "eos")
            self.assertNotIn("PRIVATE_SENTINEL", str(raised.exception) + str(diagnostic))
            self.assertFalse(target.exists())

    def test_no_artifact_for_ungrammatical_or_wrong_behavior(self):
        good, observed = simulated_model(PROMPT)
        for raw in (good + "\n", good.replace("%", "*"), good + "\n    pass"):
            with TemporaryDirectory() as root:
                target = Path(root) / "proof"
                with self.assertRaises(ProbeBlocked):
                    run_probe(GOOD_ENV, target, lambda _: (raw, observed))
                self.assertFalse(target.exists())

    def test_no_artifact_for_missing_grammar_or_bad_termination(self):
        good, observed = simulated_model(PROMPT)
        for change in ({"grammar_scope": None}, {"termination_reason": "token_limit"},
                       {"generated_token_count": MAX_NEW_TOKENS + 1}):
            with TemporaryDirectory() as root:
                target = Path(root) / "proof"
                with self.assertRaises(ProbeBlocked):
                    run_probe(GOOD_ENV, target, lambda _: (good, {**observed, **change}))
                self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
