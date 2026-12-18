/* Exact answer membership is supplied by the saved analysis. No text classification here. */
function createFlow(data) {
  const questions = new Map(data.questions.map((q, i) => [q.id, {...q, number: i + 1}]));
  const fields = ['recommended', 'first', 'mentioned', 'cited'];
  const metrics = data.report.metrics.map((m, id) => ({
    ...m, id, sets: data.evidence && Object.fromEntries(
      fields.map(key => [key, new Set(data.evidence[m.brand][key])])
    )
  }));
  const rows = data.answers.map(a => ({...a, question: questions.get(a.question_id)}))
    .sort((a, b) => a.question.number - b.question.number || a.repeat - b.repeat ||
      a.provider.localeCompare(b.provider));
  const providers = [...new Set(rows.map(a => a.provider))];
  const replayable = Boolean(data.evidence && rows.length);
  const saved = rows.map((row, i) => ({...row, serial: i + 1}));
  // A replay position is unique, but still points to a specific original answer.
  const simulations = new Map();
  function sample(size) {
    if (!replayable || ![1000, 15000].includes(size)) return saved;
    if (!simulations.has(size)) {
      simulations.set(size, Array.from({length:size}, (_,i) =>
        ({...rows[i % rows.length], serial:i+1})));
    }
    return simulations.get(size);
  }
  function measure({metric, provider, question, replay, date, type}) {
    const pool = sample(replay);
    const attempts = pool.filter(a => (!provider || provider === a.provider) &&
      (!question || question === a.question_id) && (!date || date===a.date) &&
      (!type || type === a.question.type));
    const ok = attempts.filter(a => a.status === 'ok');
    const base = data.evidence ? ok.length : data.report.coverage.ok;
    const brands = metrics.map(m => {
      const counts = {};
      for (const key of fields) {
        counts[key] = !m.sets || m[key] === null || (pool===saved && pool.length===attempts.length) ? m[key] :
          ok.reduce((n, a) => n + Number(m.sets[key].has(a.id)), 0);
      }
      return {id: m.id, name: m.brand, counts, count: counts[metric], ids: m.sets?.[metric]};
    });
    const [client, ...others] = brands;
    others.sort((a, b) => (b.count ?? -1) - (a.count ?? -1) || a.id - b.id);
    const ranked = [client, ...others];
    if (!data.evidence) return {base, attempts, ranked, client, groups: [], nodes: [], edges: []};

    const nodes = providers.filter(p => !provider || provider === p).map(p => ({
      provider: p, total: ok.filter(a => a.provider === p).length
    }));
    const active = others.filter(b => b.count > 0);
    const groups = [client, ...active.slice(0, 4)];
    if (active.length > 4) {
      // Union before counting. An answer recommending two smaller rivals counts once here.
      const members = active.slice(4);
      const ids = new Set(members.flatMap(b => [...b.ids]));
      groups.push({id: -1, name: 'Other brands', members, ids,
        count: ok.filter(a => ids.has(a.id)).length});
    }
    const edges = [];
    nodes.forEach((node, source) => groups.forEach((group, target) => {
      const count = ok.filter(a => a.provider === node.provider && group.ids.has(a.id)).length;
      if (count) edges.push({source, target, count});
    }));
    return {base, attempts, ranked, client, nodes, groups, edges};
  }

  return {measure, questions: [...questions.values()], providers, replayable, saved};
}

// Both ends of every ribbon use the same scale. Endpoints occupy disjoint intervals
// in a fixed-height viewBox. A second pass stacks the links in screen order.
function layoutFlow({nodes, groups, edges}, height = 360) {
  const gap = 1.6;
  function side(items, key) {
    return items.map((item, index) => {
      const links = edges.filter(e => e[key] === index);
      const total = links.reduce((n, e) => n + e.count, 0);
      const spacing = Math.max(0, links.length - 1) * gap;
      const slot = height / items.length;
      const limit = key === 'target' ? Math.min(64, slot * .70) : slot * .78;
      return {center: slot * (index + .5), total, spacing, scale: total ? (limit - spacing) / total : Infinity};
    });
  }
  const left = side(nodes, 'source');
  const right = side(groups, 'target');
  const unit = Math.min(36, ...left.concat(right).map(item => item.scale));
  for (const item of left.concat(right)) {
    item.size = item.total * unit + item.spacing;
    item.start = item.cursor = item.center - item.size / 2;
  }
  const ribbons = edges.map(({source, target, count}) => {
    const width = count * unit;
    const y = left[source].cursor;
    const z = right[target].cursor;
    left[source].cursor += width + gap;
    right[target].cursor += width + gap;
    return {source, target, count, y, z, width};
  });
  return {left, right, ribbons, height};
}

if (typeof module !== 'undefined') module.exports = {createFlow, layoutFlow};
