// Dev tool: exports the small data file used by ev_infer.py from a local Pokemon Showdown checkout.
// Usage: node tools/export_ev_data.js /path/to/pokemon-showdown ev_data.json
// Not used at runtime. Gen 9 is stored in full, gens 6-8 only as differences from it.
const fs = require('fs');
const psDir = process.argv[2] || require('path').join(require('os').homedir(), 'pokemon-showdown');
const outPath = process.argv[3] || 'ev_data.json';
const {Dex} = require(psDir + '/dist/sim');
const GENS = [6, 7, 8, 9];
const STATS = ['hp', 'atk', 'def', 'spa', 'spd', 'spe'];

const speciesFor = (d) => {
  const o = {};
  for (const s of d.species.all()) {
    if (s.num <= 0 || s.isNonstandard === 'CAP' || s.isNonstandard === 'Custom') continue;
    o[s.name] = [...STATS.map(k => s.baseStats[k]), ...s.types];
  }
  return o;
};
const CAT = {Physical: 'P', Special: 'S', Status: 'N'};
const movesFor = (d) => {
  const o = {};
  for (const m of d.moves.all()) {
    if (m.isNonstandard === 'CAP' || m.isNonstandard === 'Custom' || m.isMax || m.isZ) continue;
    const x = [];
    if (m.basePowerCallback) x.push('cb');
    if (m.damageCallback || m.damage) x.push('fixed');
    if (m.ohko) x.push('ohko');
    if (m.multihit) x.push('multi');
    if (m.name.startsWith('Hidden Power') || (m.isFutureMove || (m.flags && m.flags.futuremove)) || m.onEffectiveness || m.onBasePower || m.onModifyType || m.onModifyMove || m.onBeforeMove) x.push('special');
    if (m.willCrit) x.push('alwayscrit');
    if (m.onModifyPriority) x.push('prio');
    if (m.overrideOffensivePokemon) x.push('offmon');
    if (m.overrideOffensiveStat) x.push('offstat');
    if (m.overrideDefensiveStat) x.push('defstat');
    if (m.ignoreDefensive) x.push('ignoredef');
    if (m.critRatio && m.critRatio > 1) x.push('highcrit');
    for (const k of ['contact', 'slicing', 'bite', 'pulse', 'sound', 'punch']) if (m.flags && m.flags[k]) x.push(k);
    if (m.recoil || m.hasCrashDamage) x.push('recoil');
    if (m.secondaries || m.hasSheerForceBoost) x.push('secondary');
    o[m.name] = [m.basePower, m.type, CAT[m.category], m.priority, x.join(',')];
  }
  return o;
};
// Which handlers change a damage roll, and for whose benefit: 'a' = the attacker holds it, 'd' = the defender does.
const HANDLER = /^on(Any|Foe|Ally|Source)?(BasePower|Modify(Atk|SpA|Def|SpD|Damage|DamagePhase\d|STAB|Type|Move|Boost)|Effectiveness)/;
const roleOf = (e0) => {
  let a = false, d = false;
  const e = Object.assign({}, e0.condition || {}, e0);   // Metronome and friends keep their handlers in .condition
  for (const k of Object.keys(e)) {
    if (typeof e[k] !== 'function') continue;
    const m = k.match(HANDLER);
    if (!m) continue;
    const [, prefix, what] = m;
    if (prefix === 'Any' || what === 'ModifyBoost' || what === 'Effectiveness') { a = true; d = true; }
    else if (prefix === 'Source' || prefix === 'Foe' || what === 'ModifyDef' || what === 'ModifySpD') d = true;
    else a = true;
  }
  return (a ? 'a' : '') + (d ? 'd' : '');
};
const relevantNames = (list) => {
  const r = {};
  for (const e of list) { const t = roleOf(e); if (t) r[e.name] = t; }
  return r;
};
const abilitiesOf = (d) => {
  const o = {};
  for (const s of d.species.all()) {
    if (s.num <= 0 || s.isNonstandard === 'CAP' || s.isNonstandard === 'Custom') continue;
    o[s.name] = Object.values(s.abilities);
  }
  return o;
};
const itemUsers = (d) => {
  const o = {};
  for (const i of d.items.all()) if (i.itemUser && roleOf(i) && !i.isNonstandard) o[i.name] = i.itemUser;   // only items legal in this gen
  return o;
};
const chartFor = (d) => {
  const o = {};
  for (const t of d.types.all()) if (t.name !== 'Stellar' && t.name !== '???') o[t.name] = Object.fromEntries(Object.entries(t.damageTaken).filter(([k]) => d.types.get(k).exists && k !== 'prankster' && k !== 'brn' && k !== 'par' && k !== 'psn' && k !== 'tox' && k !== 'frz' && k !== 'slp' && k !== 'sandstorm' && k !== 'hail' && k !== 'snow' && k !== 'powder' && k !== 'trapped' && k !== 'Stellar' && k !== '???'));
  return o;
};
const nfeFor = (d) => d.species.all().filter(s => s.num > 0 && (s.evos || []).some(e => { const x = d.species.get(e); return x.exists && x.isNonstandard !== 'Future'; })).map(s => s.name).sort();
const diff = (base, cur) => {
  const out = {};
  for (const k of new Set([...Object.keys(base), ...Object.keys(cur)])) {
    const a = JSON.stringify(base[k]), b = JSON.stringify(cur[k]);
    if (a !== b) out[k] = cur[k] === undefined ? null : cur[k];
  }
  return out;
};
const breakable = Dex.abilities.all().filter(a => a.flags && a.flags.breakable).map(a => a.name).sort();
const weights = Object.fromEntries(Dex.species.all().filter(s => s.num > 0 && s.weighthg).map(s => [s.name, s.weighthg]));
const data = {
  breakable,
  weights,
  meta: {source: 'pokemon-showdown ' + require(psDir + '/package.json').version, gens: GENS,
         note: 'gen9 stored in full; other gens are differences from gen9 (null = absent in that gen)'},
  natures: Object.fromEntries(Dex.mod('gen9').natures.all().map(n => [n.name, [n.plus || null, n.minus || null]])),
};
const per = {};
for (const g of GENS) {
  const d = Dex.mod('gen' + g);
  per[g] = {species: speciesFor(d), moves: movesFor(d), chart: chartFor(d),
            nfe: nfeFor(d), items: relevantNames(d.items.all()), abilities: relevantNames(d.abilities.all()),
            abil: abilitiesOf(d), users: itemUsers(d)};
}
const full = per[9];
data.species = {'9': full.species};
data.moves = {'9': full.moves};
data.chart = {'9': full.chart};
data.items = {}; data.abilities = {}; data.abil = {'9': full.abil}; data.users = {};
const unionRole = (acc, add) => { for (const [k, v] of Object.entries(add)) { const cur = acc[k] || ''; acc[k] = [...new Set((cur + v).split(''))].sort().join(''); } }; data.nfe = {'9': per[9].nfe};
for (const g of GENS) {
  if (g !== 9) {
    data.species[g] = diff(full.species, per[g].species);
    data.moves[g] = diff(full.moves, per[g].moves);
    data.chart[g] = JSON.stringify(per[g].chart) === JSON.stringify(full.chart) ? 'same' : per[g].chart;
  }
  if (g !== 9) data.nfe[g] = {add: per[g].nfe.filter(x => !full.nfe.includes(x)), remove: full.nfe.filter(x => !per[g].nfe.includes(x))};
  if (g !== 9) data.abil[g] = diff(full.abil, per[g].abil);
  unionRole(data.items, per[g].items);
  unionRole(data.abilities, per[g].abilities);
  for (const [item, users] of Object.entries(per[g].users)) { const cur = data.users[item] || {users, gens: []}; cur.gens.push(g); data.users[item] = cur; }
}
fs.writeFileSync(outPath, JSON.stringify(data));
console.log(outPath, fs.statSync(outPath).size, 'bytes');
for (const g of GENS) console.log(g, 'species', Object.keys(data.species[g]).length, 'moves', Object.keys(data.moves[g]).length, 'items', Object.keys(data.items).length, 'abilities', Object.keys(data.abilities).length);
