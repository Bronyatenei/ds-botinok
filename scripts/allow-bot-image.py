"""Read live ClusterPolicy JSON on stdin; emit a guarded, namespace-scoped JSON Patch."""
import json
import sys

EXPECTED = "{{ starts_with(element.image, 'ghcr.io/bronyatenei/zero-trust') || starts_with(element.image, 'ghcr.io/bronyatenei/twitch-alarm-server') }}"
ADDITION = "(request.object.metadata.namespace == 'ds-botinok' && (starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok:') || starts_with(element.image, 'ghcr.io/bronyatenei/ds-botinok@sha256:')))"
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
    current = conditions[0]['key']
    if current == UPDATED:
        return []
    assert current == EXPECTED, 'Policy changed: review live rule manually; refusing to overwrite'
    path = f'/spec/rules/{index}/validate/foreach/0/deny/conditions/any/0/key'
    return [
        {'op': 'test', 'path': '/metadata/resourceVersion', 'value': policy['metadata']['resourceVersion']},
        {'op': 'test', 'path': path, 'value': EXPECTED},
        {'op': 'replace', 'path': path, 'value': UPDATED},
    ]


if __name__ == '__main__':
    json.dump(make_patch(json.load(sys.stdin)), sys.stdout)
    print()
