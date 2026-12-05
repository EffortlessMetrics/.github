"""Independently bind the policy checkout and the product's live PR or queue revision."""
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote

PRODUCT = 'EffortlessMetrics/perl-lsp-swarm'
POLICY = 'EffortlessMetrics/.github'
PRODUCT_ID = 1244101844
POLICY_ID = 1176803099
WORKFLOW = '.github/workflows/perl-lsp-queue-source.yml'
TARGET = '/repos/' + PRODUCT
SOURCE = '/repos/' + POLICY
OID = r'[0-9a-f]{40}'
NUMBER = r'[1-9][0-9]{0,19}'


def require(ok, reason):
    if not ok:
        raise ValueError('Queue policy subject NOT_PROVEN: ' + reason)


def oid(value):
    return isinstance(value, str) and value != '0' * 40 and re.fullmatch(OID, value)


def number(value):
    return type(value) is int and value > 0


class API:
    """GET only, restricted to GitHub's product and policy repository routes."""
    def get(self, path):
        product_read = (
            rf'/branches/main|/rules/branches/main|/git/(?:commits|trees|blobs)/{OID}|/pulls/{NUMBER}|/check-runs/{NUMBER}'
            rf'|/git/ref/(?:heads%2Fmain|pull%2F{NUMBER}%2F(?:head|merge)'
            r'|heads%2Fgh-readonly-queue%2Fmain%2F[A-Za-z0-9_.-]{1,160})'
            rf'|/pulls\?state=all&base=main&head=EffortlessMetrics%3Acodex%2F19326-native-queue-(?:bootstrap|rollback)-{OID}&per_page=2'
            rf'|/commits/{OID}/pulls\?per_page=2'
            rf'|/actions/runs/{NUMBER}(?:/attempts/{NUMBER}(?:/jobs\?per_page=100&page={NUMBER})?)?'
        )
        require(isinstance(path, str) and '..' not in path and (path in (TARGET, SOURCE)
                or re.fullmatch(re.escape(TARGET) + '(?:' + product_read + ')', path)
                or re.fullmatch(re.escape(SOURCE) + rf'/git/commits/{OID}', path)), 'untrusted API route')
        result = subprocess.run(['gh', 'api', '--hostname', 'github.com', '--method', 'GET', path],
                                check=True, capture_output=True, timeout=30)
        return json.loads(result.stdout)


def commit(api, repo, sha):
    require(oid(sha), 'invalid commit')
    obj = api.get(f'{repo}/git/commits/{sha}')
    require(obj['sha'] == sha and oid(obj['tree']['sha']), 'commit or tree identity mismatch')
    return obj


def ref_oid(api, ref):
    row = api.get(TARGET + '/git/ref/' + quote(ref.removeprefix('refs/'), safe=''))
    require(row['ref'] == ref and row['object']['type'] == 'commit' and oid(row['object']['sha']),
            'native ref does not resolve to a commit')
    return row['object']['sha']


def checked_policy(api, env, checkout):
    # These step inputs come from job.workflow_* in the externally pinned workflow.
    # The settings owner separately verifies that exact ruleset installation.
    q = env['POLICY_REVISION']
    require(env['POLICY_REPOSITORY'] == POLICY and env['POLICY_PATH'] == WORKFLOW and oid(q),
            'wrong defining workflow repository, path or generation')
    repo = api.get(SOURCE)
    require(repo['id'] == POLICY_ID and repo['full_name'] == POLICY, 'wrong policy repository')
    tree = commit(api, SOURCE, q)['tree']['sha']
    def git(*args):
        return subprocess.check_output(['git', '--no-replace-objects', '-c', 'core.fsmonitor=false',
                                        '-c', 'core.hooksPath=/dev/null', *args], cwd=checkout,
                                       env={'PATH':os.defpath, 'GIT_CONFIG_NOSYSTEM':'1',
                                            'GIT_CONFIG_GLOBAL':os.devnull}, timeout=15).decode().strip()
    require(Path(git('rev-parse', '--show-toplevel')).resolve() == Path(checkout).resolve()
            and git('rev-parse', 'HEAD^{commit}') == q and git('rev-parse', 'HEAD^{tree}') == tree
            and not git('status','--porcelain=v1','--ignored=matching','--untracked-files=all','--',
                        WORKFLOW, '.github/queue-policy'), 'policy checkout differs from its defining revision')
    for rel in (WORKFLOW, '.github/queue-policy/subject.py'):
        f = Path(checkout) / rel
        require(not f.is_symlink() and f.is_file() and git('hash-object','--no-filters','--',rel) == git('rev-parse',q+':'+rel),
                'policy file differs from defining revision')
    return q


def pr_subject(api, event, env, base):
    n = event['number']
    require(number(n) and event['action'] in {'opened', 'reopened', 'synchronize'},
            'unsupported PR lifecycle event')
    current = api.get(TARGET + f'/pulls/{n}')
    p = event['pull_request']
    head, fork = p['head']['sha'], p['head']['repo']['id']
    preview, ref = env['GITHUB_SHA'], f'refs/pull/{n}/merge'
    require(oid(head) and oid(preview) and len({base, head, preview}) == 3 and number(fork)
            and p['base']['repo']['id'] == PRODUCT_ID and p['base']['ref'] == 'main' and p['base']['sha'] == base
            and p['state'] == 'open' and type(p['draft']) is bool and p['number'] == n
            and number(p['id']) and p['id'] == current['id'] and p['draft'] is current['draft']
            and current['number'] == n and current['state'] == 'open' and current['base']['sha'] == base
            and current['base']['repo']['id'] == PRODUCT_ID and current['base']['ref'] == 'main'
            and current['head']['repo']['id'] == fork and current['head']['sha'] == head
            and current['head']['ref'] == p['head']['ref'] and current['merge_commit_sha'] == preview
            and ref == env['GITHUB_REF'] and ref_oid(api, ref) == preview
            and ref_oid(api, f'refs/pull/{n}/head') == head, 'stale or mismatched PR or preview')
    data = commit(api, TARGET, preview)
    require([r['sha'] for r in data['parents']] == [base, head], 'preview does not merge exact B/H')
    return dict(head=head, preview=preview, number=n, ref=ref), data['tree']['sha'], fork, p['head']['ref']


def group_subject(api, event, env, base):
    group = event['merge_group']
    head, ref = group['head_sha'], group['head_ref']
    require(event['action'] == 'checks_requested' and group['base_ref'] == 'refs/heads/main'
            and group['base_sha'] == base and oid(head) and head != base and head == env['GITHUB_SHA']
            and ref == env['GITHUB_REF'] and isinstance(ref, str)
            and re.fullmatch(r'refs/heads/gh-readonly-queue/main/[A-Za-z0-9_.-]{1,160}', ref)
            and '..' not in ref and ref_oid(api, ref) == head, 'wrong native queue subject')
    return dict(head=head, preview=None, number=None, ref=ref), None, PRODUCT_ID, ref.removeprefix('refs/heads/')


def check_attempt(api, subject, fork, branch):
    rid, attempt, cid = subject['run_id'], subject['run_attempt'], subject['check_run_id']
    head = subject['head']
    url = TARGET + f'/actions/runs/{rid}'
    suites = set()
    workflows = set()
    for route in (url, url + f'/attempts/{attempt}'):
        run = api.get(route)
        require(run['id'] == rid and run['run_attempt'] == attempt and run['event'] == subject['phase']
                and run['status'] == 'in_progress' and run['conclusion'] is None
                and run['repository']['id'] == PRODUCT_ID and run['head_repository']['id'] == fork
                and run['head_sha'] == head and run['head_branch'] == branch and number(run['check_suite_id']),
                'stale or unrelated workflow attempt')
        if subject['phase'] == 'pull_request' and run['pull_requests']:
            require(len(run['pull_requests']) == 1, 'ambiguous PR run')
            pr = run['pull_requests'][0]
            require(pr['number'] == subject['number'] and pr['base']['sha'] == subject['base']
                    and pr['head']['sha'] == head and pr['base']['repo']['id'] == PRODUCT_ID
                    and pr['head']['repo']['id'] == fork, 'run belongs to another PR or generation')
        suites.add(run['check_suite_id'])
        require(number(run['workflow_id']) and isinstance(run['path'], str) and run['path'], 'missing workflow identity')
        workflows.add((run['workflow_id'], run['path']))
    require(len(workflows) == 1, 'run and attempt workflow identities disagree')
    check_url = f'{TARGET}/check-runs/{cid}'
    check = api.get(check_url)
    require(check['id'] == cid and check['app']['id'] == 15368 and suites == {check['check_suite']['id']}
            and check['head_sha'] == head and check['status'] == 'in_progress' and check['conclusion'] is None,
            'unrelated native check')
    jobs = []
    total = None
    for page in range(1, 11):
        data = api.get(url + f'/attempts/{attempt}/jobs?per_page=100&page={page}')
        batch, count = data['jobs'], data['total_count']
        require(number(count) and (total is None or count == total) and isinstance(batch,list)
                and len(jobs)+len(batch) <= count, 'incomplete attempt job list')
        total = count
        jobs.extend(batch)
        if len(jobs) == total:
            break
        require(len(batch) == 100, 'truncated attempt job list')
    require(len(jobs) == total and len({j['id'] for j in jobs}) == total, 'ambiguous attempt job list')
    found = [j for j in jobs if j['check_run_url'] == 'https://api.github.com'+check_url]
    require(len(found) == 1 and found[0]['run_id'] == rid and found[0]['run_attempt'] == attempt
            and found[0]['head_sha'] == head and found[0]['status'] == 'in_progress'
            and found[0]['conclusion'] is None and number(found[0]['id'])
            and check['details_url'] == f'https://github.com/{PRODUCT}/actions/runs/{rid}/job/{found[0]["id"]}',
            'native check is not the executing job of this attempt')


def resolve(api, event, env, policy_checkout):
    phase = env['GITHUB_EVENT_NAME']
    require(phase in {'pull_request','merge_group'} and env['GITHUB_REPOSITORY'] == PRODUCT
            and env['GITHUB_REPOSITORY_ID'] == str(PRODUCT_ID)
            and event['repository']['full_name'] == PRODUCT and event['repository']['id'] == PRODUCT_ID,
            'unsupported product event')
    q = checked_policy(api, env, policy_checkout)
    repo, branch = api.get(TARGET), api.get(TARGET + '/branches/main')
    b = ref_oid(api, 'refs/heads/main')
    require(repo['full_name'] == PRODUCT and repo['id'] == PRODUCT_ID and repo['default_branch'] == 'main'
            and branch['name'] == 'main' and branch['protected'] is True and branch['commit']['sha'] == b,
            'unverified protected product main')
    ids = [env[k] for k in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'POLICY_CHECK_RUN_ID')]
    require(all(isinstance(v,str) and re.fullmatch(NUMBER, v) for v in ids), 'invalid native IDs')
    rid, attempt, cid = map(int, ids)
    choose = pr_subject if phase == 'pull_request' else group_subject
    data, preview_tree, fork, ref_name = choose(api, event, env, b)
    head = commit(api, TARGET, data['head'])
    if phase == 'merge_group':
        require([r['sha'] for r in head['parents']] == [b], 'group is not a direct squash child of B')
    trees = {'base':commit(api, TARGET, b)['tree']['sha'], 'head':head['tree']['sha']}
    if preview_tree:
        trees['preview'] = preview_tree
    subject = dict(phase=phase, base=b, **data, policy_sha=q, run_id=rid, run_attempt=attempt,
                   check_run_id=cid, trees=trees)
    check_attempt(api, subject, fork, ref_name)
    return subject
