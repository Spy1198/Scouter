// Dev tool: builds reference damage cases from the REAL Pokemon Showdown sim (no network).
// Usage: node tools/gen_damage_fixtures.js /path/to/pokemon-showdown out.json [casesPerGen] [seed]
// For each random setup it asks the sim for all 16 damage rolls (rolls ordered 100% .. 85%).
const fs = require('fs');
const psDir = process.argv[2] || require('path').join(require('os').homedir(), 'pokemon-showdown');
const outPath = process.argv[3] || 'fixtures/ev_damage_cases.json';
const perGen = parseInt(process.argv[4] || '400', 10);
let seed = parseInt(process.argv[5] || '12345', 10);
const {Battle} = require(psDir + '/dist/sim/battle');
const {Teams} = require(psDir + '/dist/sim/teams');
const {Dex} = require(psDir + '/dist/sim');

const rnd = () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const pick = (a) => a[Math.floor(rnd() * a.length)];
const STATS = ['hp', 'atk', 'def', 'spa', 'spd', 'spe'];

const ITEMS = [null, null, null, 'Leftovers', 'Choice Band', 'Choice Specs', 'Life Orb', 'Expert Belt', 'Muscle Band',
  'Wise Glasses', 'Assault Vest', 'Eviolite', 'Charcoal', 'Mystic Water', 'Black Belt', 'Silk Scarf', 'Flame Plate',
  'Sea Incense', 'Sitrus Berry', 'Air Balloon', 'Iron Ball', 'Utility Umbrella', 'Soul Dew', 'Soul Dew'];
const ABIL = [null, null, 'Pressure', 'Inner Focus', 'Huge Power', 'Pure Power', 'Guts', 'Technician', 'Adaptability',
  'Thick Fat', 'Fur Coat', 'Marvel Scale', 'Multiscale', 'Solid Rock', 'Filter', 'Tinted Lens', 'Levitate', 'Cloud Nine', 'Unaware', 'Fairy Aura', 'Dark Aura'];
const WEATHER = [null, null, null, 'sunnyday', 'raindance', 'sandstorm', 'hail', 'snowscape'];
const TERRAIN = [null, null, null, 'electricterrain', 'grassyterrain', 'mistyterrain', 'psychicterrain'];
const PYT = {electricterrain: 'electric', grassyterrain: 'grassy', mistyterrain: 'misty', psychicterrain: 'psychic'};
const PYW = {sunnyday: 'sun', raindance: 'rain', sandstorm: 'sand', hail: 'hail', snowscape: 'snow'};

function evSpread() {
  const e = {}; let left = 508;
  for (const s of STATS) { if (rnd() < 0.5) { const v = Math.min(252, 4 * Math.floor(rnd() * 64), left); e[s] = v - v % 4; left -= e[s]; } }
  return e;
}
const PLAIN_ENOUGH = ['knockoff', 'hurricane', 'thunder', 'blizzard'];   // flagged special by the sim, plain damage here
function simpleMove(m) {
  if (PLAIN_ENOUGH.includes(m.id) && m.exists && !m.isNonstandard) return true;
  return m.exists && m.category !== 'Status' && m.basePower > 0 && !m.isMax && !m.isZ && !m.isNonstandard
    && !m.basePowerCallback && !m.damageCallback && !m.damage && !m.ohko && !m.multihit
    && !m.name.startsWith('Hidden Power') && !(m.isFutureMove || (m.flags && m.flags.futuremove)) && !m.onEffectiveness && !m.onBasePower && !m.onModifyType && !m.onModifyMove && !m.onBeforeMove
    && !m.overrideOffensivePokemon && !m.overrideOffensiveStat && !m.overrideDefensiveStat && !m.ignoreDefensive;
}
const cases = [];
for (const gen of [6, 7, 8, 9]) {
  const d = Dex.mod('gen' + gen);
  const species = d.species.all().filter(s => s.num > 0 && !s.isNonstandard && s.baseStats.hp > 1 && !s.battleOnly && !s.requiredItem && !s.requiredItems && !s.requiredMove && !s.requiredAbility && !/^(Arceus|Silvally)/.test(s.name));
  const moves = d.moves.all().filter(simpleMove);
  let made = 0, tries = 0;
  while (made < perGen && tries++ < perGen * 20) {
    const lati = () => (rnd() < 0.12 ? pick(['Latios', 'Latias']) : pick(species).name);
    const A = {species: lati(), item: pick(ITEMS), ability: pick(ABIL), nature: pick(Dex.natures.all()).name,
      evs: evSpread(), ivs: rnd() < 0.15 ? {atk: 0, spa: 0} : {}, level: rnd() < 0.8 ? 100 : 50};
    const D = {species: lati(), item: pick(ITEMS), ability: pick(ABIL), nature: pick(Dex.natures.all()).name,
      evs: evSpread(), ivs: rnd() < 0.15 ? {def: 0, spd: 0} : {}, level: A.level};
    const mv = pick(moves);
    const crit0 = rnd() < 0.2;
    let w = pick(WEATHER);
    if ((w === 'snowscape' && gen < 9) || (w === 'hail' && gen >= 9)) w = null;
    const crit = crit0 || !!d.moves.get(mv.id).willCrit;
    let ter = pick(TERRAIN); if (ter === 'psychicterrain' && gen < 7) ter = null;
    const gravity = rnd() < 0.05;
    const reflect = rnd() < 0.15, ls = rnd() < 0.15, av = gen >= 7 && rnd() < 0.08;
    const aBoost = rnd() < 0.3 ? {atk: Math.floor(rnd() * 5) - 2, spa: Math.floor(rnd() * 5) - 2} : {};
    const dBoost = rnd() < 0.3 ? {def: Math.floor(rnd() * 5) - 2, spd: Math.floor(rnd() * 5) - 2} : {};
    const aStatus = rnd() < 0.2 ? 'brn' : null;
    const dStatus = rnd() < 0.15 ? 'psn' : null;
    const dFull = rnd() < 0.7;
    const mk = (x, status) => ({name: x.species, species: x.species, item: x.item || '', ability: x.ability || 'Pressure', moves: ['tackle'],
      nature: x.nature, evs: Object.assign({hp: 0, atk: 0, def: 0, spa: 0, spd: 0, spe: 0}, x.evs),
      ivs: Object.assign({hp: 31, atk: 31, def: 31, spa: 31, spd: 31, spe: 31}, x.ivs), level: x.level, gender: 'M'});
    let b;
    try {
      b = new Battle({formatid: `gen${gen}customgame@@@!teampreview`, seed: [1, 2, 3, 4],
        p1: {name: 'a', team: Teams.pack([mk(A)])}, p2: {name: 'b', team: Teams.pack([mk(D)])}});
    } catch (e) { if (!global.__e) { global.__e = 1; console.log("battle err", e.message.slice(0,200)); } continue; }
    const atk = b.p1.active[0], def = b.p2.active[0];
    if (!atk || !def) { if (!global.__a) { global.__a = 1; console.log("no active", b.p1.active.length, b.p1.pokemon.length, A.species, A.item); } continue; }
    Object.assign(atk.boosts, aBoost); Object.assign(def.boosts, dBoost);
    if (aStatus) { atk.status = aStatus; atk.statusState = {id: aStatus}; }
    if (dStatus) { def.status = dStatus; def.statusState = {id: dStatus}; }
    if (w) b.field.setWeather(w, atk);
    if (ter) b.field.setTerrain(ter, atk);
    if (gravity) b.field.addPseudoWeather('gravity', atk);
    if (reflect) b.p2.addSideCondition('reflect', def);
    if (ls) b.p2.addSideCondition('lightscreen', def);
    if (av) b.p2.addSideCondition('auroraveil', def);
    if (!dFull) def.hp = Math.max(1, def.maxhp - 1);
    b.activePokemon = atk; b.activeTarget = def;     // Unaware looks at these
    const rolls = [];
    let ok = true;
    for (let r = 0; r < 16; r++) {
      b.random = () => r;
      const move = b.dex.getActiveMove(mv.id);
      move.willCrit = crit;
      let dmg;
      try { dmg = b.actions.getDamage(atk, def, move, true); } catch (e) { if (!global.__g) { global.__g = 1; console.log("dmg err", e.stack.split("\n").slice(0,3).join(" | ")); } ok = false; break; }
      rolls.push(dmg === false || dmg === undefined ? 0 : dmg);
    }
    if (!ok) continue;
    cases.push({gen, level: A.level, atk: {...A, status: aStatus, boosts: aBoost}, def: {...D, status: dStatus, boosts: dBoost, full: dFull},
      move: mv.name, crit, weather: w ? PYW[w] : null, terrain: ter ? PYT[ter] : null, gravity, reflect, light_screen: ls, aurora_veil: av,
      rolls, atk_stat: {atk: atk.storedStats.atk, spa: atk.storedStats.spa}, def_stats: {hp: def.maxhp, def: def.storedStats.def, spd: def.storedStats.spd}});
    made++;
  }
  console.log('gen', gen, made);
}
fs.writeFileSync(outPath, JSON.stringify(cases));
console.log(outPath, fs.statSync(outPath).size, 'bytes', cases.length, 'cases');
