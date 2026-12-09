'use strict';

// Execute the real actions/github-script body with synthetic API responses.
// This deliberately reads no policy copy and performs no network access.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

async function loadWorkflowScript(workflowFile) {
  const workflow = fs.readFileSync(
    path.join(__dirname, '..', '.github', 'workflows', workflowFile),
    'utf8',
  );
  const lines = workflow.split(/\r?\n/);
  const start = lines.indexOf('          script: |');
  assert.notEqual(start, -1, 'the workflow keeps its executable github-script body');
  // Keep blank lines inside the block and stop at the first non-empty line
  // that is not indented as script body. A filter would silently drop blank
  // lines and could keep lines after the block that share the indent.
  const body = [];
  for (const line of lines.slice(start + 1)) {
    if (line.trim() === '') {
      body.push('');
      continue;
    }
    if (!line.startsWith('            ')) break;
    body.push(line.slice(12));
  }
  return body.join('\n');
}

// Captured from native squash-queue run 43158183620. PR #19295 was open when
// this event ran; its current merged state is deliberately not replayed here.
const BASE_SHA = '5dfecf1602bbcd83494893840c0f8795dba492e0';
const GROUP_SHA = '3b7cb31996c2c75a6c96dc22d365a70aedd8d138';
const PR_HEAD_SHA = 'd1ea95fd0c2d7166c6943d9cd1f870e7bc304fb1';
const PR_NUMBER = 19295;
const PREVIEW_SHA = 'a'.repeat(40);
const TREE_SHA = 'bb9f518257d60692b5b318a4fc3ffbcc06ad183d';
const PR_ID = 'pr-node';
const REPO_ID = 'repository-node';
const UPDATED = '2026-11-12T04:55:00Z';
const ENQUEUED = '2026-11-12T04:57:37Z';
const SOURCE_REF = 'openbot/19262-domain6-blob-oid';
const PUSH = { ref: `refs/heads/${SOURCE_REF}`, after: PR_HEAD_SHA, timestamp: '2026-11-12T03:53:32Z' };
const HEAD_REF = `refs/heads/gh-readonly-queue/main/pr-${PR_NUMBER}-${BASE_SHA}`;

const title = (text, login = 'author') => ({ title: text, user: { login }, labels: [] });

function queuePr(overrides = {}) {
  return {
    number: PR_NUMBER, body: null, node_id: PR_ID, updated_at: UPDATED, merge_commit_sha: PREVIEW_SHA,
    state: 'open', draft: false,
    ...title('perf(release): reuse Domain6 listing object ids (#19262)'),
    ...overrides,
    base: { ref: 'main', sha: BASE_SHA, ...(overrides.base || {}) },
    head: { sha: PR_HEAD_SHA, ref: SOURCE_REF, repo: { node_id: REPO_ID }, ...(overrides.head || {}) },
  };
}

// The captured event above supplied G, B, H and the queue ref. These API
// objects are fixtures for independent native reads, not a hosted observation.
function queueObservation(currentPr) {
  const oid = value => ({ oid: value });
  return {
    id: REPO_ID,
    base: { target: oid(BASE_SHA) },
    group: { target: { oid: GROUP_SHA, tree: oid(TREE_SHA), committedDate: ENQUEUED,
      parents: { totalCount: 1, nodes: [oid(BASE_SHA)] } } },
    mergeQueue: {
      configuration: { maximumEntriesToBuild: 1, maximumEntriesToMerge: 1, mergeMethod: 'SQUASH' },
      entries: { totalCount: 1, pageInfo: { hasNextPage: false }, nodes: [
        { id: 'entry-1', position: 1, state: 'AWAITING_CHECKS', enqueuedAt: ENQUEUED,
          baseCommit: oid(BASE_SHA), headCommit: oid(GROUP_SHA), pullRequest: { number: PR_NUMBER } },
      ] },
    },
    pullRequest: { id: PR_ID, headRefName: SOURCE_REF, headRefOid: PR_HEAD_SHA, headRef: { target: oid(PR_HEAD_SHA) }, headRepository: { id: REPO_ID }, updatedAt: UPDATED, title: currentPr?.title,
      isInMergeQueue: true, mergeQueueEntry: { id: 'entry-1' },
      labels: { pageInfo: { hasNextPage: false }, nodes: [...(currentPr?.labels || [])] },
      potentialMergeCommit: { oid: PREVIEW_SHA, tree: oid(TREE_SHA),
        parents: { totalCount: 2, nodes: [oid(BASE_SHA), oid(PR_HEAD_SHA)] } } },
  };
}

async function runQueue({ mergeGroup = {}, currentPr = queuePr(), pullsGet = null,
    changeObservation = () => {}, activity = [PUSH], runtime = {}, action = 'checks_requested' } = {}) {
  const failures = [];
  const readPrs = [];
  const infos = [];
  const github = {
    request: async (route, params) => {
      assert.equal(route, 'GET /repos/{owner}/{repo}/activity');
      assert.deepEqual(params, { owner: 'EffortlessMetrics', repo: 'perl-lsp-swarm', ref: `refs/heads/${SOURCE_REF}`,
        direction: 'desc', per_page: 1, headers: { 'X-GitHub-Api-Version': '2022-11-28' } });
      return { data: activity };
    },
    graphql: async (query, vars) => {
      assert.match(query, /mergeQueue\(branch: \$branch\)/);
      assert.match(query, /potentialMergeCommit/);
      assert.deepEqual(vars, { owner: 'EffortlessMetrics', repo: 'perl-lsp-swarm', member: PR_NUMBER,
        branch: currentPr.base.ref, base: `refs/heads/${currentPr.base.ref}`, group: context.ref });
      const repository = queueObservation(currentPr);
      changeObservation(repository);
      return { repository };
    },
    rest: {
      pulls: {
        get: async ({ pull_number: number }) => {
          readPrs.push(number);
          if (pullsGet) return pullsGet(number);
          if (!currentPr) throw new Error('PR not found');
          return { data: currentPr };
        },
      },
    },
  };
  const context = {
    eventName: 'merge_group', sha: GROUP_SHA,
    ref: typeof mergeGroup.head_ref === 'string'
      ? `refs/heads/${mergeGroup.head_ref.replace(/^refs\/heads\//, '')}` : HEAD_REF,
    ...runtime,
    repo: { owner: 'EffortlessMetrics', repo: 'perl-lsp-swarm' },
    payload: {
      action, repository: { node_id: REPO_ID, id: 1244101844, full_name: 'EffortlessMetrics/perl-lsp-swarm' },
      merge_group: {
        base_sha: BASE_SHA,
        head_sha: GROUP_SHA,
        base_ref: 'refs/heads/main',
        head_ref: HEAD_REF,
        ...mergeGroup,
      },
    },
  };
  const outputs = {};
  const core = {
    setOutput: (name, value) => { outputs[name] = value; },
    setFailed: (message) => failures.push(message),
    info: (message) => infos.push(message),
  };

  // actions/github-script invokes this exact body as an async function.
  const execute = new AsyncFunction('core', 'github', 'context', 'require', 'process', await loadWorkflowScript('perl-lsp-title.yml'));
  await execute(core, github, context, require, {env: {GITHUB_RUN_ID: '915', GITHUB_RUN_ATTEMPT: '2'}});
  if (failures.length) assert.deepEqual(outputs, {});
  return { failures, readPrs, infos, outputs };
}

async function runPr(pr, change = () => {}) {
  const repo = {id:1244101844, full_name:'EffortlessMetrics/perl-lsp-swarm'};
  const current = {...pr, base:{...pr.base,repo},head:{...pr.head,repo:{id:77}}};
  const context = {
    repo:{owner:'EffortlessMetrics', repo:'perl-lsp-swarm'}, eventName:'pull_request',
    actor:'maintainer', sha:PREVIEW_SHA, ref:'refs/pull/' + PR_NUMBER + '/merge',
    payload:{action:'opened',repository:repo,pull_request:structuredClone(current),number:PR_NUMBER},
  };
  const parents = [{sha:BASE_SHA},{sha:PR_HEAD_SHA}];
  change(current, parents, context);
  const github = {rest:{
    pulls:{get:async () => ({data:current})},
    repos:{getBranch:async () => ({data:{protected:true,commit:{sha:BASE_SHA}}})},
    git:{getCommit:async () => ({data:{sha:PREVIEW_SHA,parents}})},
  }};
  const execute = new AsyncFunction('context','github','core', await loadWorkflowScript('perl-lsp-title.yml'));
  await execute(context, github, {setFailed:message => {throw Error(message);}});
}

test('a green PR with an unchanged head can fail native qualification after a rename', async () => {
  const pr = queuePr();
  await runPr(pr);
  assert.deepEqual((await runQueue({currentPr:pr})).failures, []);
  pr.title = 'now missing an issue';
  const result = await runQueue({currentPr:pr});
  assert.deepEqual(result.readPrs,[PR_NUMBER]);
  assert.match(result.failures.join(' '), /no issue reference/);
});

test('PR predicate retains issue, placeholder, release, label and exact bot cases', async () => {
  for (const pr of [
    queuePr({title:'change (#23)'}), queuePr({title:'change (#0000)'}), queuePr({title:'v1.2.3'}),
    queuePr({title:'change',labels:[{name:'skip-title-check'}]}),
    queuePr({title:'change',user:{login:'dependabot[bot]'}}),
  ]) await runPr(pr);
  await assert.rejects(runPr(queuePr({title:'change',user:{login:'dependabot-like'}})), /Missing issue/);
});

test('PR identity and permissions fail closed', async () => {
  for (const change of [
    pr => {pr.head.sha = GROUP_SHA;}, pr => {pr.merge_commit_sha = GROUP_SHA;},
    (pr, parents) => parents.reverse(), pr => {pr.base.ref = 'other';},
    pr => {pr.labels = null;}, (pr, parents, ctx) => {ctx.payload.repository.id = 999;},
  ]) await assert.rejects(runPr(queuePr(),change));
});

test('native result requires a live singleton, exact refs, matching metadata and parents', async () => {
  for (const changeObservation of [
    r => {r.mergeQueue.entries.nodes = [];},
    r => {r.mergeQueue.entries.pageInfo.hasNextPage = true;},
    r => {r.mergeQueue.configuration.maximumEntriesToMerge = 2;},
    r => {r.mergeQueue.entries.nodes[0].pullRequest.number++;},
    r => {r.mergeQueue.entries.nodes[0].headCommit.oid = PR_HEAD_SHA;},
    r => {r.pullRequest.title = 'changed during read';},
    r => {r.pullRequest.potentialMergeCommit.parents.nodes.reverse();},
    r => {r.group.target.tree.oid = GROUP_SHA;},
  ]) assert.ok((await runQueue({changeObservation})).failures.length);
  assert.ok((await runQueue({activity:[]})).failures.length);
});
test('document current default draft behavior and unsupported refresh events', async () => {
  for (const action of ['opened','reopened','synchronize']) {
    await runPr(queuePr({draft:true,labels:[]}), (_pr,_parents,ctx) => {ctx.payload.action=action;});
    await assert.rejects(runPr(queuePr({draft:true,labels:[],title:'unticketed'}), (_pr,_parents,ctx) => {ctx.payload.action=action;}), /Missing issue/);
  }
  for (const action of ['edited','labeled','ready_for_review']) {
    await assert.rejects(runPr(queuePr(), (_pr,_parents,ctx) => {ctx.payload.action=action;}));
  }
});

test('same-head change after G completion requires a new observation', async () => {
  const pr = queuePr();
  const before = await runQueue({currentPr:pr});
  assert.deepEqual(before.failures, []);
  const h = pr.head.sha;
  pr.title = 'missing ticket';
  assert.equal(pr.head.sha, h);
  assert.deepEqual(before.failures, []); // saved receipt does not update itself
  assert.match((await runQueue({currentPr:pr})).failures.join(' '), /no issue reference/);
});

test('ordinary event workflow envelope has one read-only metadata step and no other jobs', () => {
  const pathToWorkflow = path.join(__dirname, '..', '.github', 'workflows', 'perl-lsp-title.yml');
  const raw = fs.readFileSync(pathToWorkflow,'utf8');
  const mark = '          script: |\n';
  const [prefix,body,...rest] = raw.split(mark);
  assert.equal(rest.length, 0);
  assert.deepEqual(prefix.trimEnd().split('\n'), [
    'name: Protected Perl LSP title','on:','  pull_request:','  merge_group:',
    'permissions:','  contents: read','  pull-requests: read','jobs:','  title:',
    '    name: validate-title','    runs-on: ubuntu-24.04','    timeout-minutes: 5',
    '    steps:','      - name: Validate live title and subject',
    '        uses: actions/github-script@3a2844b7e9c422d3c10d287c895573f7108da1b3',
    '        with:',
  ]);
  assert.ok(body.split('\n').every(l => l.trim() === '' || l.startsWith('            ')));
});
