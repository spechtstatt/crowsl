import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


LAB = Path(__file__).resolve().parent / "experiments" / "access_integrated_github_lab.py"
SPEC = importlib.util.spec_from_file_location("access_integrated_github_lab", LAB)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class AccessIntegratedLabTests(unittest.TestCase):
    branch = "crowsl-access-regression"
    oid = "a" * 40

    def test_read_and_delete_use_their_method_specific_github_ref_endpoint(self):
        calls = []

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return ("{\"object\":{\"sha\":\"%s\"}}" % self.oid).encode()

        def request(request, **_kwargs):
            calls.append((request.full_url, request.get_method()))
            response = Response()
            response.oid = self.oid
            return response

        with patch.object(MODULE.urllib.request, "urlopen", side_effect=request):
            self.assertEqual(MODULE.ref_oid("unused", self.branch), self.oid)
            MODULE.github_request("unused", "DELETE", self.branch)

        self.assertEqual(calls[0][1], "GET")
        self.assertIn("/git/ref/heads/" + self.branch, calls[0][0])
        self.assertEqual(calls[1][1], "DELETE")
        self.assertIn("/git/refs/heads/" + self.branch, calls[1][0])

    def test_cleanup_requires_exact_commit_before_delete(self):
        calls = []
        responses = [(200, self.oid), (200, self.oid), (204, None), (404, None)]

        def fake_request(_token, method, branch):
            calls.append((method, branch))
            status, value = responses.pop(0)
            if method == "GET" and status == 200:
                return status, {"object": {"sha": value}}
            return status, None

        with patch.object(MODULE, "github_request", side_effect=fake_request):
            self.assertTrue(MODULE.remove_remote_branch("unused", self.branch, self.oid))

        self.assertEqual([method for method, _branch in calls],
                         ["GET", "GET", "DELETE", "GET"])


if __name__ == "__main__":
    unittest.main()
