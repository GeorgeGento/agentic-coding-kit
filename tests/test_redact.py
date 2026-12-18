"""Tests for core/bin/redact.py. Run: python -m unittest tests.test_redact -v

Every "secret" below is made up for the test.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

REDACT = Path(__file__).resolve().parent.parent / "core" / "bin" / "redact.py"
sys.path.insert(0, str(REDACT.parent))
import redact  # noqa: E402

RUN_TIMEOUT = 30
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk"
VALID_IBAN = "GB82 WEST 1234 5698 7654 32"
# Vendor-shaped fixtures are assembled here so the literal never sits in the file: secret
# scanners (a host's push protection, our own `check --staged`) match on shape and can't
# tell a fixture from a real key.
STRIPE_PREFIX = "sk_" + "live_"
STRIPE_KEY = STRIPE_PREFIX + "4eC39HqLyjWDarjtT1zdp7dc"
GITHUB_TOKEN = "gh" + "p_" + "abcdefghijklmnopqrstuvwxyzABCDEF0123"
AWS_KEY_ID = "AK" + "IA" + "IOSFODNN7EXAMPLE"

MASKED = [  # (text, marker type, fragment that must be gone)
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----", "private-key", "MIIEow"),
    (f"Authorization: Bearer {JWT}", "jwt", "dBjftJeZ"),
    (f"key {STRIPE_KEY} here", "api-key", "4eC39HqLyjWDarjtT1zdp7dc"),
    (GITHUB_TOKEN, "api-key", "abcdefghijkl"),
    (AWS_KEY_ID, "api-key", "IOSFODNN7"),
    ("mongodb+srv://admin:S3cr3tPass@cluster0.example.net/app", "password", "S3cr3tPass"),
    ("DB_PASSWORD=hunter2", "secret", "hunter2"),
    ("export API_KEY='abc123'", "secret", "abc123"),
    ("config/.env.local:3:JWT_SECRET=zzTop99", "secret", "zzTop99"),
    ('"client_secret": "a8f3k29dk3l1m5n7p0q2"', "secret", "a8f3k29dk3l1m5n7p0q2"),
    ("contact jane.doe@example.com today", "email", "jane.doe"),
    (f"pay to {VALID_IBAN} please", "iban", "WEST 1234"),
    ("call +30 210 123 4567 now", "phone", "210 123"),
    # a key cut off by `head` or `grep -A2`: no END line, the body still goes
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA7x9kd0a1\nq83kd9a0d8fj3kd9s0a8", "private-key", "q83kd9a0d8fj"),
    ("> Authorization: Bearer abc123def456ghi789", "token", "abc123def456"),
    ("redis://:s3cretPw9@cache.local:6379", "password", "s3cretPw9"),  # no user name
]
UNTOUCHED = [
    "commit 3f2a9c1e5b7d4a6f8e0c2b4d6f8a0c2e4b6d8f0a",  # git hash
    "id 550e8400-e29b-41d4-a716-446655440000",  # uuid
    "order 1234567890 shipped",
    "password: string;",  # a type annotation
    "const token = getToken();",
    "accessToken: createAccessTokenV2(user)",
    "MAX_TOKENS=4096",
    "DB_PASSWORD=changeme",
    "API_KEY=${API_KEY}",
    "git@github.com:owner/repo.git",
    "npm install @scope/pkg@1.2.3",
    "mongodb://localhost:27017/app",  # no credentials
    "GB00 WEST 1234 5698 7654 32",  # iban-shaped, wrong checksum
    "version 1.2.3 took 1234 ms at 2026-12-18T10:11:12Z",
    # settings that describe a secret (lifetime, place, name) are not the secret
    "TOKEN_TTL=1h", "SECRET_MANAGER_REGION=us-east-1", "TOKEN_URL=https://auth.example.com/oauth/token",
    "AUTH_TOKEN_EXPIRES_IN=15m", "PASSWORD_POLICY=strict", "TOKEN_EXPIRY=3600s",
    "secretName: 'my-app-secret-12345-abcdef'", "secretPath = '/run/secrets/db_password_2024_prod'",
    "mockToken: 'test-token-123456789'",
    "+1734516000000", "+20261218123456",  # added numbers at the start of a diff line, not phones
]


def remove_tree(path):
    """rmtree that also removes git's read-only object files (Windows), so no temp folder is left."""
    def retry_writable(function, target, _error):
        os.chmod(target, stat.S_IWRITE)
        function(target)
    handler = {"onexc": retry_writable} if sys.version_info >= (3, 12) else {"onerror": retry_writable}
    shutil.rmtree(path, **handler)


class RedactTextTests(unittest.TestCase):
    def test_each_secret_shape_is_masked_with_its_type(self):
        for text, kind, fragment in MASKED:
            with self.subTest(text=text):
                masked, counts = redact.redact_text(text)
                self.assertIn(f"[redacted:{kind}]", masked)
                self.assertNotIn(fragment, masked)
                self.assertEqual(counts[kind], 1)

    def test_ordinary_text_is_left_alone(self):
        for text in UNTOUCHED:
            with self.subTest(text=text):
                masked, counts = redact.redact_text(text)
                self.assertEqual(masked, text)
                self.assertFalse(counts)

    def test_connection_string_keeps_user_and_host(self):
        masked, _ = redact.redact_text("postgres://app:hunter2@db.local:5432/shop")
        self.assertEqual(masked, "postgres://app:[redacted:password]@db.local:5432/shop")

    def test_allow_list_literal_and_regex(self):
        fixture = STRIPE_PREFIX + "fixture0123456789012345"
        allow = redact.compile_allow([STRIPE_PREFIX + "fixture[0-9]+", "public(key"])  # 2nd is not a valid regex
        masked, counts = redact.redact_text(fixture, allow)
        self.assertEqual(masked, fixture)
        self.assertFalse(counts)
        self.assertEqual(allow[1].pattern, re.escape("public(key"))

    def test_masking_is_stable_when_run_twice(self):
        once, _ = redact.redact_text("\n".join(text for text, _, _ in MASKED))
        twice, counts = redact.redact_text(once)
        self.assertEqual(once, twice)
        self.assertFalse(counts)


class RedactRowsTests(unittest.TestCase):
    def test_sensitive_columns_are_masked_whole_and_others_kept(self):
        rows = [{"id": 7, "email": "a@b.io", "passwordHash": "x", "firstName": "Ann", "status": "paid",
                 "profile": {"phone": "123", "discardedAt": None, "note": "mail me at z@y.org"},
                 "resetToken": None, "tags": ["vip"]}]
        counts = Counter()
        masked = redact.redact_rows(rows, (), counts)[0]
        for key in ("email", "passwordHash", "firstName"):
            self.assertEqual(masked[key], "[redacted:column]", key)
        self.assertEqual(masked["profile"]["phone"], "[redacted:column]")
        self.assertEqual(masked["profile"]["note"], "mail me at [redacted:email]")  # by pattern
        self.assertEqual((masked["id"], masked["status"], masked["tags"]), (7, "paid", ["vip"]))
        self.assertIsNone(masked["resetToken"])  # an unset field stays visible as unset
        self.assertIsNone(masked["profile"]["discardedAt"])
        self.assertEqual(counts["column"], 4)

    def test_column_names_are_matched_on_whole_words(self):
        sensitive = ["email", "user_email", "emailAddress", "phone_number", "mobile", "password_hash",
                     "hashedPassword", "resetToken", "refresh_token", "api_key", "tax_id", "vatNumber",
                     "date_of_birth", "home_address", "billingAddress", "zip_code", "lastName", "iban", "SSN"]
        ordinary = ["id", "status", "className", "businessName", "ip_address", "email_verified", "max_tokens",
                    "token_count", "tokenizer", "salt_level", "name", "productName", "created_at", "key",
                    "sort_key", "discardedAt", "address_count", "phoneVerifiedAt"]
        for name in sensitive:
            with self.subTest(name=name):
                self.assertTrue(redact.is_sensitive_column(name))
        for name in ordinary:
            with self.subTest(name=name):
                self.assertFalse(redact.is_sensitive_column(name))

    def test_input_is_not_mutated(self):
        rows = [{"email": "a@b.io"}]
        redact.redact_rows(rows, (), Counter())
        self.assertEqual(rows, [{"email": "a@b.io"}])


class StagedDiffTests(unittest.TestCase):
    DIFF = "\n".join([
        "diff --git a/src/config.ts b/src/config.ts",
        "--- a/src/config.ts",
        "+++ b/src/config.ts",
        "@@ -10,0 +11,3 @@ export const config = {",
        "+  host: 'db.local',",
        "+  url: 'postgres://app:hunter2@db.local/shop',",
        "+  owner: 'jane@example.com',",
        "@@ -40 +44 @@",
        f"-  key: '{STRIPE_KEY}',",
        f"+  apiKey: '{STRIPE_KEY}',",
    ])

    def test_reports_file_line_and_type_only_for_added_secrets(self):
        findings = redact.staged_findings(self.DIFF)
        self.assertEqual(findings, ["src/config.ts:12 password", "src/config.ts:44 api-key"])
        self.assertNotIn("hunter2", " ".join(findings))  # never the value

    def test_emails_do_not_block_a_commit(self):
        self.assertFalse([f for f in redact.staged_findings(self.DIFF) if "email" in f])


class CliTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="aw-redact-test-"))
        self.addCleanup(remove_tree, self.dir)
        self.settings = self.dir / "settings.toml"

    def _run(self, *args, stdin="", cwd=None):
        env = {**os.environ, redact.ENV_SETTINGS: str(self.settings)}
        return subprocess.run([sys.executable, str(REDACT), *args], input=stdin.encode("utf-8"),
                              capture_output=True, timeout=RUN_TIMEOUT, env=env, cwd=cwd or self.dir)

    def test_text_masks_stdin_and_keeps_unicode(self):
        proc = self._run("text", stdin="Γειά ● DB_PASSWORD=hunter2\n")
        self.assertEqual(proc.stdout.decode("utf-8"), "Γειά ● DB_PASSWORD=[redacted:secret]\n")

    def test_rows_prints_masked_json(self):
        proc = self._run("rows", stdin=json.dumps([{"id": 1, "email": "a@b.io"}]))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), [{"id": 1, "email": "[redacted:column]"}])

    def test_rows_with_bad_input_prints_nothing_and_fails(self):
        proc = self._run("rows", stdin="[app] connected\n[{\"email\": \"a@b.io\"}]")
        self.assertEqual(proc.returncode, redact.EXIT_FOUND)
        self.assertEqual(proc.stdout, b"")
        self.assertIn(b"not JSON", proc.stderr)

    def test_unknown_arguments_print_usage(self):
        proc = self._run("nope")
        self.assertEqual(proc.returncode, redact.EXIT_USAGE)
        self.assertIn(b"usage:", proc.stderr)

    def _git(self, *args):
        subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True, timeout=RUN_TIMEOUT)

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_check_staged_fails_on_a_staged_secret_and_passes_when_clean(self):
        self._git("init", "-q")
        (self.dir / "ok.txt").write_text("hello\n", encoding="utf-8")
        self._git("add", "ok.txt")
        self.assertEqual(self._run("check", "--staged").returncode, 0)
        (self.dir / "conf.txt").write_text("a\nDB_PASSWORD=hunter2\n", encoding="utf-8")
        self._git("add", "conf.txt")
        proc = self._run("check", "--staged")
        self.assertEqual(proc.returncode, redact.EXIT_FOUND)
        self.assertEqual(proc.stdout.decode("utf-8").split(), ["conf.txt:2", "secret"])
        self.assertNotIn(b"hunter2", proc.stdout + proc.stderr)


class HookTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="aw-redact-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.settings = self.dir / "settings.toml"

    def _hook(self, stdin):
        env = {**os.environ, redact.ENV_SETTINGS: str(self.settings)}
        proc = subprocess.run([sys.executable, str(REDACT), "hook"], input=stdin.encode("utf-8"),
                              capture_output=True, timeout=RUN_TIMEOUT, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout else None

    def test_replaces_the_result_in_the_same_shape(self):
        response = {"stdout": "DB_PASSWORD=hunter2\nok", "stderr": "", "interrupted": False, "isImage": False}
        output = self._hook(json.dumps({"tool_name": "Bash", "tool_response": response}))["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        self.assertEqual(output["updatedToolOutput"],
                         {**response, "stdout": "DB_PASSWORD=[redacted:secret]\nok"})
        self.assertIn("1 value(s) masked (secret 1)", output["additionalContext"])

    def test_string_and_nested_results_are_masked(self):
        self.assertEqual(redact.hook_output({"tool_response": "mail a@b.io"})["hookSpecificOutput"]
                         ["updatedToolOutput"], "mail [redacted:email]")
        nested = {"content": [{"type": "text", "text": "mail a@b.io"}]}
        self.assertEqual(redact.hook_output({"tool_response": nested})["hookSpecificOutput"]
                         ["updatedToolOutput"], {"content": [{"type": "text", "text": "mail [redacted:email]"}]})

    def test_input_with_a_byte_order_mark_is_still_read(self):
        output = self._hook("﻿" + json.dumps({"tool_response": "mail a@b.io"}))
        self.assertEqual(output["hookSpecificOutput"]["updatedToolOutput"], "mail [redacted:email]")

    def test_clean_output_stays_silent(self):
        self.assertIsNone(self._hook(json.dumps({"tool_name": "Bash", "tool_response": {"stdout": "ok"}})))
        self.assertIsNone(self._hook(json.dumps({"tool_name": "Bash"})))

    def test_disabled_in_settings_stays_silent(self):
        self.settings.write_text("[redact]\nenabled = false\n", encoding="utf-8")
        self.assertIsNone(self._hook(json.dumps({"tool_response": "DB_PASSWORD=hunter2"})))

    def test_a_crash_warns_instead_of_blanking_the_output(self):
        output = self._hook("{ not json")["hookSpecificOutput"]
        self.assertNotIn("updatedToolOutput", output)
        self.assertIn("NOT masked", output["additionalContext"])


if __name__ == "__main__":
    unittest.main()
