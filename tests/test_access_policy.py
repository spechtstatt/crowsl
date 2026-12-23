import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import access_policy


def policy(**changes):
    value = {
        'version': 1,
        'instance': 'dev',
        'enabled': True,
        'network': 'restricted',
        'targets': {'origin': 'https://github.com/acme/widget.git'},
        'operations': {
            'git.fetch': {'origin': ['refs/heads/main']},
            'git.push': {'origin': ['refs/heads/feature-one']},
        },
    }
    value.update(changes)
    return value


class AccessPolicyTests(unittest.TestCase):
    def compile(self, value=None, network='restricted'):
        return access_policy.compile_policy(policy() if value is None else value,
                                            trusted_network_profile=network)

    def reject(self, value=None, network='restricted'):
        with self.assertRaises(access_policy.PolicyError):
            self.compile(value, network)

    def test_compiles_explicit_active_grants_and_returns_new_data(self):
        source = policy(targets={'origin': 'HTTPS://GITHUB.COM:443/acme/widget.git'})
        compiled = self.compile(source)
        self.assertEqual(compiled['targets'], {'origin': 'https://github.com/acme/widget.git'})
        self.assertEqual(compiled['operations'], source['operations'])
        self.assertIsNot(compiled, source)
        self.assertEqual(source['targets']['origin'], 'HTTPS://GITHUB.COM:443/acme/widget.git')

    def test_disabled_default_deny_policy_has_no_grants(self):
        result = self.compile(policy(enabled=False, targets={}, operations={}))
        self.assertEqual(result['targets'], {})
        self.assertEqual(result['operations'], {})

    def test_enabled_policy_requires_at_least_one_explicit_grant(self):
        self.reject(policy(targets={}, operations={}))

    def test_disabled_policy_cannot_retain_active_targets_or_grants(self):
        self.reject(policy(enabled=False))

    def test_offline_active_snapshot_must_be_disabled_and_empty(self):
        self.assertEqual(self.compile(policy(enabled=False, network='offline', targets={}, operations={}),
                                      network='offline')['operations'], {})
        self.reject(policy(network='offline'), network='offline')
        self.reject(policy(enabled=False, network='offline'), network='offline')

    def test_network_profile_must_match_trusted_instance_state(self):
        self.reject(policy(network='offline'), network='restricted')
        self.reject(policy(), network='offline')

    def test_instance_and_target_names_are_validated(self):
        self.reject(policy(instance='../other'))
        self.reject(policy(targets={'bad/name': 'https://github.com/acme/widget'}))

    def test_schema_rejects_missing_unknown_and_wrongly_typed_fields(self):
        value = policy()
        del value['enabled']
        self.reject(value)
        self.reject(policy(extra='ignored'))
        self.reject(policy(version=True))
        self.reject(policy(enabled=1))
        self.reject(policy(operations=[]))

    def test_only_named_git_operations_and_exact_grant_keys_are_allowed(self):
        self.reject(policy(operations={'git.clone': {'origin': ['refs/heads/main']}}))
        self.reject(policy(operations={'git.fetch': {'origin': []}}))
        self.reject(policy(operations={'git.fetch': {'origin': ['refs/heads/main'], 'other': []}}))

    def test_grants_require_defined_unique_targets_and_refs(self):
        self.reject(policy(operations={'git.fetch': {'missing': ['refs/heads/main']}}))
        self.reject(policy(operations={'git.fetch': {'origin': ['refs/heads/main', 'refs/heads/main']}}))
        self.reject(policy(targets={'origin': 'https://github.com/acme/widget.git',
                                    'unused': 'https://github.com/acme/other.git'}))

    def test_each_target_has_its_own_exact_ref_list(self):
        source = policy(
            targets={'origin': 'https://github.com/acme/widget.git',
                     'mirror': 'https://git.example.org/acme/widget.git'},
            operations={
                'git.fetch': {'origin': ['refs/heads/main'],
                              'mirror': ['refs/heads/stable', 'refs/heads/release/v1']},
            },
        )
        compiled = self.compile(source)
        self.assertEqual(compiled['operations']['git.fetch'], {
            'origin': ['refs/heads/main'],
            'mirror': ['refs/heads/stable', 'refs/heads/release/v1'],
        })

    def test_urls_reject_non_https_credentials_ports_queries_fragments_and_unsafe_hosts(self):
        invalid = [
            'http://github.com/acme/widget',
            'https://user@github.com/acme/widget',
            'https://user:secret@github.com/acme/widget',
            'https://github.com:444/acme/widget',
            'https://github.com/acme/widget?redirect=elsewhere',
            'https://github.com/acme/widget#fragment',
            'https://localhost/acme/widget',
            'https://git.local/acme/widget',
            'https://127.0.0.1/acme/widget',
            'https://[::1]/acme/widget',
            'https://github.com/acme/%2e%2e/other',
            'https://github.com/acme\\other/widget',
            'https://github.com/acme/../widget',
            'https://github.com/acme//widget',
            'https://github.com/',
        ]
        for url in invalid:
            with self.subTest(url=url):
                self.reject(policy(targets={'origin': url}))

    def test_refs_are_exact_branch_names_not_wildcards_or_refspecs(self):
        invalid = [
            'main',
            'refs/tags/v1',
            'refs/heads/*',
            'refs/heads/main*',
            'refs/heads/main:other',
            'refs/heads/../other',
            'refs/heads/.hidden',
            'refs/heads/trailing.',
            'refs/heads/name.lock',
            'refs/heads/a//b',
            'refs/heads/name?other',
            'refs/heads/name[other',
            'refs/heads/name\\other',
            'refs/heads/name@{upstream}',
            'refs/heads/name\nother',
        ]
        for ref in invalid:
            with self.subTest(ref=ref):
                grant = {'git.fetch': {'origin': [ref]}}
                self.reject(policy(operations=grant))

    def test_refs_are_ascii_and_at_most_1024_bytes(self):
        prefix = 'refs/heads/'
        at_limit = prefix + 'a' * (1024 - len(prefix))
        compiled = self.compile(policy(operations={'git.fetch': {'origin': [at_limit]}}))
        self.assertEqual(compiled['operations']['git.fetch']['origin'], [at_limit])
        self.reject(policy(operations={'git.fetch': {'origin': [at_limit + 'a']}}))
        self.reject(policy(operations={'git.fetch': {'origin': ['refs/heads/café']}}))

    def test_nested_objects_are_not_mutated(self):
        source = policy()
        before = copy.deepcopy(source)
        self.compile(source)
        self.assertEqual(source, before)

    def test_authorize_returns_url_for_exact_trusted_grant(self):
        active = self.compile()
        self.assertEqual(access_policy.authorize(
            active, trusted_instance='dev', trusted_network_profile='restricted',
            operation='git.fetch', target='origin', ref='refs/heads/main'),
            'https://github.com/acme/widget.git')

    def test_authorize_rejects_cross_instance_and_wrong_network_profile(self):
        active = self.compile()
        with self.assertRaises(access_policy.PolicyError):
            access_policy.authorize(active, trusted_instance='other',
                                    trusted_network_profile='restricted',
                                    operation='git.fetch', target='origin',
                                    ref='refs/heads/main')
        with self.assertRaises(access_policy.PolicyError):
            access_policy.authorize(active, trusted_instance='dev',
                                    trusted_network_profile='offline',
                                    operation='git.fetch', target='origin',
                                    ref='refs/heads/main')

    def test_authorize_rejects_ungranted_operation_target_and_ref(self):
        active = self.compile()
        for operation, target, ref in (
            ('git.clone', 'origin', 'refs/heads/main'),
            ('git.push', 'origin', 'refs/heads/main'),
            ('git.fetch', 'mirror', 'refs/heads/main'),
            ('git.fetch', 'origin', 'refs/heads/private'),
        ):
            with self.subTest(operation=operation, target=target, ref=ref):
                with self.assertRaises(access_policy.PolicyError):
                    access_policy.authorize(active, trusted_instance='dev',
                                            trusted_network_profile='restricted',
                                            operation=operation, target=target, ref=ref)

    def test_authorize_rejects_disabled_or_offline_snapshot(self):
        disabled = self.compile(policy(enabled=False, targets={}, operations={}))
        with self.assertRaises(access_policy.PolicyError):
            access_policy.authorize(disabled, trusted_instance='dev',
                                    trusted_network_profile='restricted',
                                    operation='git.fetch', target='origin',
                                    ref='refs/heads/main')
        offline = self.compile(policy(enabled=False, network='offline', targets={}, operations={}),
                               network='offline')
        with self.assertRaises(access_policy.PolicyError):
            access_policy.authorize(offline, trusted_instance='dev',
                                    trusted_network_profile='offline',
                                    operation='git.fetch', target='origin',
                                    ref='refs/heads/main')


if __name__ == '__main__':
    unittest.main()
