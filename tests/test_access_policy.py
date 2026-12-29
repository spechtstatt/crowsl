import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import access_policy


def policy(**changes):
    value = {
        'version': 2,
        'instance': 'dev',
        'enabled': True,
        'network': 'restricted',
        'targets': {'origin': 'https://github.com/acme/widget.git'},
        'operations': {'git.fetch': ['origin'], 'git.push': ['origin']},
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

    def test_compiles_explicit_target_tool_grants(self):
        source = policy(targets={'origin': 'HTTPS://GITHUB.COM:443/acme/widget.git'})
        compiled = self.compile(source)
        self.assertEqual(compiled['targets'], {'origin': 'https://github.com/acme/widget.git'})
        self.assertEqual(compiled['operations'], source['operations'])
        self.assertEqual(compiled['version'], 2)
        self.assertIsNot(compiled, source)

    def test_old_branch_scoped_policy_is_not_silently_expanded(self):
        self.reject(policy(version=1, operations={
            'git.fetch': {'origin': ['refs/heads/main']},
        }))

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

    def test_only_named_tool_operations_and_target_lists_are_allowed(self):
        for operations in (
            {'git.clone': ['origin']},
            {'git.fetch': []},
            {'git.fetch': ['missing']},
            {'git.fetch': ['origin', 'origin']},
            {'git.fetch': 'origin'},
            {'git.fetch': ['origin'], 'unknown': ['origin']},
        ):
            with self.subTest(operations=operations):
                self.reject(policy(operations=operations))
        self.reject(policy(targets={'origin': 'https://github.com/acme/widget.git',
                                    'unused': 'https://github.com/acme/other.git'}))

    def test_rest_grant_allows_fixed_api_base_url_without_git_grant(self):
        source = policy(targets={'api': 'https://api.github.com'},
                        operations={'rest.request': ['api']})
        self.assertEqual(self.compile(source)['targets'], {'api': 'https://api.github.com'})

    def test_one_tool_operation_can_name_multiple_targets(self):
        source = policy(
            targets={'origin': 'https://github.com/acme/widget.git',
                     'mirror': 'https://git.example.org/acme/widget.git'},
            operations={'git.fetch': ['origin', 'mirror']},
        )
        self.assertEqual(self.compile(source)['operations']['git.fetch'], ['origin', 'mirror'])

    def test_urls_reject_non_https_credentials_ports_queries_fragments_and_unsafe_hosts(self):
        invalid = [
            'http://github.com/acme/widget', 'https://user@github.com/acme/widget',
            'https://user:secret@github.com/acme/widget', 'https://github.com:444/acme/widget',
            'https://github.com/acme/widget?redirect=elsewhere', 'https://github.com/acme/widget#fragment',
            'https://localhost/acme/widget', 'https://git.local/acme/widget',
            'https://127.0.0.1/acme/widget', 'https://[::1]/acme/widget',
            'https://github.com/acme/%2e%2e/other', 'https://github.com/acme\\other/widget',
            'https://github.com/acme/../widget', 'https://github.com/acme//widget',
        ]
        for url in invalid:
            with self.subTest(url=url):
                self.reject(policy(targets={'origin': url}))

    def test_nested_objects_are_not_mutated(self):
        source = policy()
        before = copy.deepcopy(source)
        self.compile(source)
        self.assertEqual(source, before)

    def test_authorize_allows_provider_controlled_refs_for_granted_tool_target(self):
        active = self.compile()
        for ref in ('refs/heads/main', 'refs/heads/release/v2'):
            self.assertEqual(access_policy.authorize(
                active, trusted_instance='dev', trusted_network_profile='restricted',
                operation='git.fetch', target='origin', ref=ref),
                'https://github.com/acme/widget.git')
        for ref in ('refs/tags/v1', 'refs/heads/../bad', 'main'):
            with self.subTest(ref=ref), self.assertRaises(access_policy.PolicyError):
                access_policy.authorize(active, trusted_instance='dev',
                                        trusted_network_profile='restricted',
                                        operation='git.fetch', target='origin', ref=ref)

    def test_authorize_rejects_cross_instance_network_and_ungranted_tool_target(self):
        active = self.compile()
        for instance, network, operation, target in (
            ('other', 'restricted', 'git.fetch', 'origin'),
            ('dev', 'offline', 'git.fetch', 'origin'),
            ('dev', 'restricted', 'git.delete', 'origin'),
            ('dev', 'restricted', 'git.fetch', 'mirror'),
        ):
            with self.subTest(instance=instance, network=network, operation=operation, target=target):
                with self.assertRaises(access_policy.PolicyError):
                    access_policy.authorize(active, trusted_instance=instance,
                                            trusted_network_profile=network,
                                            operation=operation, target=target,
                                            ref='refs/heads/main')

    def test_authorize_rejects_disabled_or_offline_snapshot(self):
        disabled = self.compile(policy(enabled=False, targets={}, operations={}))
        with self.assertRaises(access_policy.PolicyError):
            access_policy.authorize(disabled, trusted_instance='dev',
                                    trusted_network_profile='restricted', operation='git.fetch',
                                    target='origin', ref='refs/heads/main')
        offline = self.compile(policy(enabled=False, network='offline', targets={}, operations={}),
                               network='offline')
        with self.assertRaises(access_policy.PolicyError):
            access_policy.authorize(offline, trusted_instance='dev',
                                    trusted_network_profile='offline', operation='git.fetch',
                                    target='origin', ref='refs/heads/main')

    def test_authorize_allows_rest_target_without_git_ref_and_denies_missing_grant(self):
        active = self.compile(policy(targets={'api': 'https://api.github.com'},
                                     operations={'rest.request': ['api']}))
        self.assertEqual(access_policy.authorize(
            active, trusted_instance='dev', trusted_network_profile='restricted',
            operation='rest.request', target='api'), 'https://api.github.com')
        with self.assertRaises(access_policy.PolicyError):
            access_policy.authorize(active, trusted_instance='dev',
                                    trusted_network_profile='restricted',
                                    operation='git.fetch', target='api', ref='refs/heads/main')


if __name__ == '__main__':
    unittest.main()
