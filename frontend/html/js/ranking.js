const BeaconRanking = (() => {
  const limit = 4;
  const words = event => event.detail.toLowerCase()
    .replace(/https?:\/\/\S+/g, '')
    .replace(/\b(?:alertsf|alert|attn|update|final|the|and|for|due|to|at|of|a|an|in|on|is|are|has|been|from|with|please|delays?|service|regular|resuming|cleared|resolved|incident|area|avoid|expect|residual|both|directions?)\b/g, '')
    .match(/[a-z0-9]+/g) || [];

  function sameIncident(a, b) {
    if (a.key === b.key) return true;
    if (a.kind === 'forecast' || b.kind === 'forecast') return false;
    if (a.kind === 'alert' || b.kind === 'alert') {
      const [warning, other] = a.kind === 'alert' ? [a, b] : [b, a];
      if (other.kind === 'alert') return warning.title === other.title && warning.end === other.end;
      return other.kind === 'city' && warning.local && other.detail.toLowerCase().includes(warning.title.toLowerCase());
    }
    const left = new Set(words(a));
    const right = new Set(words(b));
    const shared = [...left].filter(w => right.has(w)).length;
    if (!shared) return false;
    return shared === Math.max(left.size, right.size) ||
      (shared >= 3 && shared / Math.min(left.size, right.size) >= 0.8);
  }

  function prepare(events, now = Date.now()) {
    // Keep resolution notices as context for matching earlier, separately posted delays.
    const latest = [];
    for (const event of events.filter(e => e.end > now).sort((a, b) => b.sent - a.sent)) {
      const match = latest.find(other => sameIncident(event, other));
      if (!match) latest.push(event);
      else if (!match.resolved && (event.local && !match.local ||
               event.kind === 'alert' && match.kind === 'city')) {
        latest[latest.indexOf(match)] = event;
      }
    }
    const priority = e => e.kind === 'forecast' ? 0 : !e.local ? 1 : e.urgent ? 5 : e.planned ? 2 : 3;
    const ranked = latest.filter(e => !e.resolved)
      .sort((a, b) => priority(b) - priority(a) || b.sent - a.sent);
    return { ranked, resolutions: latest.filter(e => e.resolved).slice(0, 8) };
  }

  function board(events, selection) {
    if (selection && Array.isArray(selection.groups)) {
      // Backend references are offsets into this exact response, never model IDs.
      const read = group => group.map(index => events[index]);
      return {
        groups: selection.groups.slice(0, limit).map(read),
        overflow: (selection.overflow || []).map(read)
      };
    }
    // Compatibility with an older server during rollout.
    const { ranked } = prepare(events);
    const air = ranked.find(event => event.kind === 'air');
    if (air) {
      ranked.splice(ranked.indexOf(air), 1);
      ranked.splice(ranked.filter(event => event.local && event.kind !== 'forecast').length, 0, air);
    }
    return { groups: ranked.slice(0, limit).map(event => [event]), overflow: [] };
  }

  return { prepare, board, limit };
})();

if (typeof module !== 'undefined') module.exports = BeaconRanking;
