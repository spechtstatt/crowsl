import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "images" / "access-worker"))
import worker


class AccessWorkerProtocolTests(unittest.TestCase):
    target = "https://github.com/acme/widget.git"
    ref = "refs/heads/topic/nested"

    def test_ref_parser_accepts_git_branch_names_and_internal_staging_refs(self):
        for ref in (self.ref, "refs/heads/-starts-with-dash", "refs/crowsl/remote-staging/" + "a" * 32):
            with self.subTest(ref=ref):
                self.assertTrue(worker.valid_ref(ref))

    def test_ref_parser_rejects_names_git_does_not_allow(self):
        for ref in ("refs/tags/v1", "refs/heads/topic..bad", "refs/heads/topic.",
                    "refs/heads/topic//nested", "refs/heads/topic@{1}",
                    "refs/crowsl/remote-staging/" + "A" * 32):
            with self.subTest(ref=ref):
                self.assertFalse(worker.valid_ref(ref))

    def test_push_requires_same_exact_source_and_destination(self):
        prefix = ["push", "--no-verify", "--porcelain", self.target]
        self.assertTrue(worker.valid_request(prefix + [f"{self.ref}:{self.ref}"], self.target))
        self.assertFalse(worker.valid_request(
            prefix + [f"{self.ref}:refs/heads/another"], self.target))
        self.assertFalse(worker.valid_request(
            prefix + [f"{self.ref}:refs/tags/v1"], self.target))
        self.assertFalse(worker.valid_request(
            prefix + [f"{self.ref}:{self.ref}:extra"], self.target))

    def test_fixed_protocol_accepts_expected_fetch_and_rejects_extra_git_options(self):
        fetch = ["fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                 self.target, f"{self.ref}:refs/crowsl/remote-staging/" + "b" * 32]
        self.assertTrue(worker.valid_request(fetch, self.target))
        self.assertFalse(worker.valid_request(fetch + ["--upload-pack=sh"], self.target))
        self.assertTrue(worker.valid_request(["rev-parse", "--is-bare-repository"], self.target))
        self.assertFalse(worker.valid_request(["config", "--global", "x.y", "z"], self.target))


if __name__ == "__main__":
    unittest.main()
