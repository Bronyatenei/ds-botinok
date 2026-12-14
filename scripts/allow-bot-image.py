"""Read live ClusterPolicy JSON on stdin; emit a guarded, namespace-scoped JSON Patch."""
import json
import sys

EXPECTED = "{{ starts_with(element.image, 'ghcr.io/bronyatenei/zero-trust') || starts_with(element.image, 'ghcr.io/bronyatenei/twitch-alarm-server') }}"
OLD_ADDITION = "(request.object.metadata.namespace == 'ds-botinok' && (starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok@sha256:')))"
LEGACY_ADDITION = "(request.object.metadata.namespace == 'ds-botinok' && (starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok@sha256:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok-dashboard:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok-dashboard@sha256:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok-dashboard-db:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok-dashboard-db@sha256:')))"
ADDITION = "(request.object.metadata.namespace == 'ds-botinok' && (starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok@sha256:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok-dashboard:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok-dashboard@sha256:')))"
OLD_UPDATED = '{{ ' + EXPECTED[3:-3] + ' || ' + OLD_ADDITION + ' }}'
LEGACY_UPDATED = '{{ ' + EXPECTED[3:-3] + ' || ' + LEGACY_ADDITION + ' }}'
UPDATED = '{{ ' + EXPECTED[3:-3] + ' || ' + ADDITION + ' }}'


def make_patch(policy):
    assert policy['metadata']['name'] == 'zero-trust-baseline', 'Unexpected policy'
    matches = [(i, rule) for i, rule in enumerate(policy['spec']['rules']) if rule['name'] == 'require-trusted-registry']
    assert len(matches) == 1, 'Unexpected trusted registry rule layout'
    index, rule = matches[0]
    foreach = rule['validate']['foreach']
    assert len(foreach) == 1 and foreach[0]['list'] == 'request.object.spec.containers[]', 'Unexpected foreach layout'
    conditions = foreach[0]['deny']['conditions']['any']
    assert len(conditions) == 1 and conditions[0]['operator'] == 'Equals' and conditions[0]['value'] is False, 'Unexpected condition'
    path = f'/spec/rules/{index}/validate/foreach/0/deny/conditions/any/0/key'
    current = conditions[0]['key']
    if current == UPDATED:
        return []
    if current == EXPECTED:
        expected_current = EXPECTED
    elif current in {OLD_UPDATED, LEGACY_UPDATED}:
        expected_current = current
    else:
        raise AssertionError('Policy changed: review live rule manually; refusing to overwrite')
    return [
        {'op': 'test', 'path': '/metadata/resourceVersion', 'value': policy['metadata']['resourceVersion']},
        {'op': 'test', 'path': path, 'value': expected_current},
        {'op': 'replace', 'path': path, 'value': UPDATED},
    ]


if __name__ == '__main__':
    json.dump(make_patch(json.load(sys.stdin)), sys.stdout)
    print()
