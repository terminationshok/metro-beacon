// Classic script so the NWS dashboard also works when opened from disk.
const BeaconFeeds = (() => {
  const endpoint = 'https://api.weather.gov/alerts/active?area=CA';
  const counties = new Set(['001', '013', '041', '055', '075', '081', '085', '095', '097']);
  // MTR public zones and the Sacramento office's Solano County zones.
  const zones = new Set([
    'CAZ006', 'CAZ502', 'CAZ503', 'CAZ504', 'CAZ505', 'CAZ506', 'CAZ508',
    'CAZ509', 'CAZ510', 'CAZ512', 'CAZ513', 'CAZ514', 'CAZ515',
    'CAZ151', 'CAZ153', 'CAZ155', 'CAZ156'
  ]);
  const list = value => Array.isArray(value) ? value : [];
  const clean = value => typeof value === 'string' ? value.trim() : '';

  function alertSummary(title, description, headline) {
    const summary = description.replace(/^\*?\s*WHAT\.{2,}\s*/i, '')
      .split(/\s+\*\s*(?:WHERE|WHEN|IMPACTS|ADDITIONAL DETAILS)\b/i)[0].replace(/\s+/g, ' ');
    const labels = [...summary.matchAll(/(?:^|(?<=[.!?])\s+)For the ([^,]+?(?:Warning|Advisory|Watch|Statement|Emergency)),\s*/gi)];
    const index = labels.findIndex(label => label[1].toLowerCase() === title.toLowerCase());
    if (index !== -1) {
      const label = labels[index];
      return summary.slice(label.index + label[0].length, labels[index + 1]?.index).trim() || headline;
    }
    return (labels.length && headline) || summary || headline;
  }

  function inBayArea(p) {
    const codes = [...list(p.geocode?.UGC), ...list(p.affectedZones).map(url => clean(url).split('/').pop())];
    return codes.some(code => zones.has(code) || (/^CAC\d{3}$/.test(code) && counties.has(code.slice(-3)))) ||
      list(p.geocode?.SAME).some(code => /^\d06\d{3}$/.test(code) && counties.has(String(code).slice(-3)));
  }

  function weatherAlerts(data, now = Date.now()) {
    if (!Array.isArray(data?.features)) throw new Error('Invalid NWS response');
    const messages = data.features.map(f => f?.properties).filter(p =>
      p?.status === 'Actual' && ['Alert', 'Update', 'Cancel'].includes(p.messageType) &&
      clean(p.id) && Date.parse(p.sent) <= now
    ).sort((a, b) => Date.parse(a.sent) - Date.parse(b.sent));

    // Use CAP references to replace superseded bulletins, retaining their FIFO position.
    const queue = new Map();
    const byId = new Map();
    for (const p of messages) {
      const sent = Date.parse(p.sent);
      let issued = sent;
      for (const ref of list(p.references)) {
        const prior = byId.get(ref?.identifier);
        const stamp = prior?.issued ?? Date.parse(ref?.sent);
        if (Number.isFinite(stamp)) issued = Math.min(issued, stamp);
        if (prior && queue.get(prior.key)?.id === ref.identifier) queue.delete(prior.key);
      }
      // Separate geographic segments of the same VTEC event can be active concurrently.
      const vtec = clean(p.parameters?.VTEC?.[0]).match(/\.([A-Z]{4}\.\w{2}\.\w\.\d{4})\./)?.[1];
      const scope = [...list(p.geocode?.UGC)].sort().join(',') || clean(p.areaDesc);
      const key = vtec && scope ? vtec + '/' + scope : p.id;
      issued = Math.min(issued, queue.get(key)?.issued ?? issued);
      byId.set(p.id, { key, issued });
      queue.delete(key);
      const expires = Date.parse(p.expires);
      const eventEnd = Date.parse(p.ends);
      const end = Number.isFinite(eventEnd) ? eventEnd : expires;
      const onset = Date.parse(p.onset);
      if (p.messageType === 'Cancel' || !(end > now && expires > now) || !inBayArea(p) || !clean(p.event)) continue;

      const title = clean(p.event);
      const description = clean(p.description) || clean(p.headline);
      const summary = alertSummary(title, description, clean(p.headline));
      queue.set(key, {
        id: p.id, title, issued, sent, expires, end, summary,
        onset: Number.isFinite(onset) ? onset : null,
        openEnded: !Number.isFinite(eventEnd),
        effective: Date.parse(p.effective) || sent,
        area: clean(p.areaDesc) || 'Bay Area',
        bulletin: [description, clean(p.instruction)].filter(Boolean).join('\n\n'),
        coastal: /surf|beach|coast|tsunami|rip current/i.test(title),
        url: 'https://api.weather.gov/alerts/' + encodeURIComponent(p.id)
      });
    }
    return [...queue.values()].sort((a, b) => a.issued - b.issued || a.id.localeCompare(b.id));
  }

  async function load() {
    const response = await fetch(endpoint, {
      credentials: 'omit', referrerPolicy: 'no-referrer', signal: AbortSignal.timeout(12000)
    });
    if (!response.ok) throw new Error('NWS HTTP ' + response.status);
    return weatherAlerts(await response.json());
  }

  return { weatherAlerts, load };
})();

if (typeof module !== 'undefined') module.exports = BeaconFeeds;
