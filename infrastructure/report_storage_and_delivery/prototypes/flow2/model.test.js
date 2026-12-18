const assert = require('node:assert/strict');
const test = require('node:test');
const {createFlow, layoutFlow} = require('./model.js');

function fixture() {
  const providers = ['chatgpt_search', 'google_ai_overviews', 'grok'];
  const questions = [{id: 'q1'}, {id: 'q2'}];
  const answers = [...'abcdef'].map((id, i) => ({
    id, repeat: 1, provider: providers[i % 3], question_id: questions[Math.floor(i / 3)].id,
    status: i === 4 ? 'error' : i === 5 ? 'no_overview' : 'ok'
  }));
  const evidence = {};
  function brand(name, recommended, first = '', mentioned = recommended, cited = null) {
    evidence[name] = {
      recommended: [...recommended], first: [...first], mentioned: [...mentioned], cited: [...(cited ?? '')]
    };
    return {
      brand: name, recommended: recommended.length, first: first.length, mentioned: mentioned.length,
      cited: cited === null ? null : cited.length
    };
  }
  const metrics = [
    brand('Client', 'abc', 'b', 'abcd', 'd'),
    brand('A', 'abcd', 'acd'), brand('B', 'abcd', '', 'abcd', ''),
    brand('C', 'abc'), brand('D', 'abc'), brand('E', 'abc'), brand('F', 'ac')
  ];
  return {questions, answers, evidence, report: {metrics, coverage: {planned: 6, ok: 4, error: 1, no_overview: 1}}};
}

test('one ribbon per provider and destination, with unique answers in the tail', () => {
  const result = createFlow(fixture()).measure({metric: 'recommended'});
  const {attempts, base, nodes, groups, edges} = result;
  assert.equal(attempts.length, 6);
  assert.equal(base, 4);
  assert.deepEqual(nodes.map(n => n.total), [2, 1, 1]);
  assert.deepEqual(groups.map(g => g.name), ['Client', 'A', 'B', 'C', 'D', 'Other brands']);
  assert.deepEqual(groups.at(-1).members.map(b => b.name), ['E', 'F']);
  assert.equal(groups.at(-1).count, 3);
  assert.equal(edges.length, 18);
  assert.equal(new Set(edges.map(e => [e.source, e.target].join('/'))).size, 18);
  assert.deepEqual(edges.filter(e => e.target === 1).map(e => e.count), [2, 1, 1]);
  assert.deepEqual(edges.filter(e => e.target === 5).map(e => e.count), [1, 1, 1]);
});

test('question and service filters recompute recommendations, mentions and distinct first picks', () => {
  const {measure} = createFlow(fixture());
  const first = measure({metric: 'first'});
  assert.deepEqual(first.groups.map(g => [g.name, g.count]), [['Client', 1], ['A', 3]]);
  assert.equal(first.edges.reduce((n, e) => n + e.count, 0), first.base);
  const single = measure({metric: 'recommended', question: 'q2', provider: 'chatgpt_search'});
  assert.deepEqual(single.attempts.map(a => a.id), ['d']);
  assert.deepEqual(single.groups.map(g => [g.name, g.count]), [['Client', 0], ['A', 1], ['B', 1]]);
  assert.deepEqual(single.client.counts, {recommended: 0, first: 0, mentioned: 1, cited: 1});
  const failed = measure({metric: 'mentioned', question: 'q2', provider: 'grok'});
  assert.equal(failed.attempts[0].status, 'no_overview');
  assert.equal(failed.base, 0);
  assert.deepEqual(layoutFlow(failed).ribbons, []);
});

test('citation counts distinguish a missing website from a known site with no links', () => {
  const {ranked, groups, edges} = createFlow(fixture()).measure({metric: 'cited'});
  assert.equal(ranked.find(b => b.name === 'A').count, null);
  assert.equal(ranked.find(b => b.name === 'B').count, 0);
  assert.deepEqual(groups.map(b => b.name), ['Client']);
  assert.deepEqual(edges, [{source: 0, target: 0, count: 1}]);
});

test('restricted evidence leaves full-report totals intact and disables the replay and ribbons', () => {
  const data = fixture();
  data.evidence = null;
  data.answers = data.answers.slice(0, 1);
  const model = createFlow(data);
  const result = model.measure({metric: 'recommended', replay: 15000});
  assert.equal(model.replayable, false);
  assert.equal(result.attempts.length, 1);
  assert.equal(result.base, 4);
  assert.equal(result.client.count, 3);
  assert.deepEqual(result.edges, []);
});

function checkLayout(result) {
  for (const height of [240, 360]) {
    const {ribbons, left, right} = layoutFlow(result, height);
    assert.equal(ribbons.length, 18);
    const unit = ribbons[0].width / ribbons[0].count;
    assert.ok(unit > 0);
    for (const r of ribbons) assert.ok(Math.abs(r.width - unit * r.count) < 1e-8);
    for (const [key, side, index] of [['y', left, 'source'], ['z', right, 'target']]) {
      let end = 0;
      for (const r of [...ribbons].sort((a, b) => a[key] - b[key])) {
        const node = side[r[index]];
        assert.ok(r[key] >= end && r[key] >= node.start);
        end = r[key] + r.width;
        assert.ok(end <= height && end <= node.start + node.size + 1e-8);
      }
    }
  }
}

for (const [replay, usable, matches] of [[1000, 668, 501], [15000, 10000, 7500]]) {
  test(`${replay} replay positions keep 18 proportional ribbons with disjoint endpoints`, () => {
    const result = createFlow(fixture()).measure({metric: 'recommended', replay});
    assert.equal(new Set(result.attempts.map(a => a.serial)).size, replay);
    assert.equal(result.base, usable);
    assert.equal(result.client.count, matches);
    assert.equal(result.groups.at(-1).count, matches);
    checkLayout(result);
  });
}

test('15,000 distinct merged answers preserve tail membership and exact filters without replay', () => {
  const data = fixture();
  // Give each three-provider batch a distinct question and globally unique answer IDs.
  const batch = data.answers.slice(0, 3);
  data.questions = Array.from({length: 5000}, (_, i) => ({id: 'q' + i, type: i % 2 ? 'cost' : 'compare'}));
  data.answers = data.questions.flatMap((q, i) => {
    const date = i < 2500 ? '2026-12-17' : '2026-12-18';
    return batch.map(a => ({...a, id: q.id + '-' + a.id, question_id: q.id, date}));
  });
  data.report.coverage = {planned: 15000, ok: 15000, error: 0, no_overview: 0};
  for (const metric of data.report.metrics) {
    const evidence = data.evidence[metric.brand];
    for (const [field, ids] of Object.entries(evidence)) {
      evidence[field] = data.answers.filter(a => ids.includes(a.id.at(-1))).map(a => a.id);
      if (metric[field] !== null) metric[field] = evidence[field].length;
    }
  }
  const {measure} = createFlow(data);
  const state = {metric: 'recommended', replay: 0};
  const result = measure(state);
  assert.equal(new Set(result.attempts.map(a => a.id)).size, 15000);
  assert.deepEqual(result.nodes.map(n => n.total), [5000, 5000, 5000]);
  const tail = result.groups.at(-1);
  assert.deepEqual(tail.members.map(m => m.count), [15000, 10000]);
  assert.equal(tail.count, 15000);
  checkLayout(result);
  const subset = measure({...state, date: '2026-12-18', type: 'cost'});
  assert.deepEqual(subset.nodes.map(n => n.total), [1250, 1250, 1250]);
  assert.equal(subset.groups.at(-1).count, 3750);
  const filtered = measure({...state, provider: 'grok', question: 'q4999'});
  assert.deepEqual(filtered.attempts.map(a => a.id), ['q4999-c']);
  assert.equal(filtered.groups.at(-1).count, 1);
});
