// Dev tool: reference damage cases from the REAL Pokemon Showdown sim for the effects a replay shows as they happen
// (Tera, Protosynthesis / Quark Drive, Flash Fire, Supreme Overlord, the Ruin abilities, Ogerpon's masks, Mold Breaker,
// power-boosting abilities and moves that use another stat).
// Usage: node tools/gen_state_damage_fixtures.js /path/to/pokemon-showdown out.json [cases] [seed]
const fs = require('fs');
const psDir = process.argv[2] || require('path').join(require('os').homedir(), 'pokemon-showdown');
const outPath = process.argv[3] || 'fixtures/ev_damage_state_cases.json';
const total = parseInt(process.argv[4] || '900', 10);
let seed = parseInt(process.argv[5] || '4242', 10);
const {Battle} = require(psDir + '/dist/sim/battle');
const {Teams} = require(psDir + '/dist/sim/teams');
const {Dex} = require(psDir + '/dist/sim');
const rnd = () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const pick = (a) => a[Math.floor(rnd() * a.length)];
const STATS = ['hp', 'atk', 'def', 'spa', 'spd', 'spe'];
const SPECIES = ['Dragapult', 'Garchomp', 'Kingambit', 'Heatran', 'Toxapex', 'Corviknight', 'Clefable', 'Gholdengo', 'Great Tusk',
  'Iron Valiant', 'Dondozo', 'Tyranitar', 'Rotom-Wash', 'Zapdos', 'Gliscor', 'Ting-Lu', 'Chansey', 'Dragonite', 'Weavile', 'Scizor'];
const MOVES = ['Earthquake', 'Close Combat', 'Flamethrower', 'Surf', 'Thunderbolt', 'Psychic', 'Shadow Ball', 'Knock Off', 'Iron Head',
  'Dragon Claw', 'Night Slash', 'Leaf Blade', 'Crunch', 'Aura Sphere', 'Dark Pulse', 'Double-Edge', 'Brave Bird', 'Facade', 'Psyshock',
  'Secret Sword', 'Psystrike', 'Body Press', 'Mach Punch', 'Aqua Jet', 'Mud-Slap', 'Rapid Spin', 'Water Pulse', 'Fire Fang', 'U-turn',
  'Flare Blitz', 'Hex', 'Sacred Sword', 'Ice Shard', 'Tackle'];
const PLAIN_ABIL = ['Pressure', 'Pressure', 'Inner Focus', 'Adaptability', 'Technician', 'Thick Fat', 'Multiscale', 'Levitate', 'Unaware', 'Fur Coat'];
const A_ABIL = ['Tough Claws', 'Sharpness', 'Strong Jaw', 'Mega Launcher', 'Reckless', 'Mold Breaker', 'Teravolt', 'Turboblaze',
  'Vessel of Ruin', 'Sword of Ruin', 'Tablets of Ruin', 'Beads of Ruin', 'Protosynthesis', 'Quark Drive', 'Flash Fire', 'Supreme Overlord'];
const D_ABIL = ['Vessel of Ruin', 'Sword of Ruin', 'Tablets of Ruin', 'Beads of Ruin', 'Protosynthesis', 'Quark Drive'];
const ITEMS = [null, null, 'Leftovers', 'Choice Band', 'Choice Specs', 'Life Orb', 'Assault Vest', 'Muscle Band', 'Charcoal'];
const TYPES = Dex.types.all().map(t => t.name).filter(t => t !== 'Stellar' && t !== '???');
const WEATHER = [null, null, null, 'sunnyday', 'raindance', 'sandstorm', 'snowscape'];
const PYW = {sunnyday: 'sun', raindance: 'rain', sandstorm: 'sand', snowscape: 'snow'};
const evs = () => { const e = {}; let left = 508; for (const s of STATS) if (rnd() < 0.5) { const v = Math.min(252, 4 * Math.floor(rnd() * 64), left); e[s] = v - v % 4; left -= e[s]; } return e; };

const cases = [];
let tries = 0;
while (cases.length < total && tries++ < total * 4) {
  const ogerpon = rnd() < 0.1;
  const mon = (abilities) => ({species: pick(SPECIES), item: pick(ITEMS), ability: pick(abilities), nature: pick(Dex.natures.all()).name, evs: evs(), ivs: {}, level: 100});
  const A = mon(rnd() < 0.7 ? A_ABIL : PLAIN_ABIL), D = mon(rnd() < 0.3 ? D_ABIL : PLAIN_ABIL);
  let move = pick(MOVES);
  if (ogerpon) {
    const form = pick(['Wellspring', 'Hearthflame', 'Cornerstone']);
    Object.assign(A, {species: 'Ogerpon-' + form, item: form + ' Mask', ability: 'Pressure'});
    if (rnd() < 0.6) move = 'Ivy Cudgel';
  }
  const types = Dex.species.get(A.species).types;
  if (!ogerpon && rnd() < 0.35) A.tera = rnd() < 0.5 ? Dex.moves.get(move).type : rnd() < 0.5 ? pick(types) : pick(TYPES);
  if (rnd() < 0.3) D.tera = pick(TYPES);
  for (const x of [A, D]) {
    if ((x.ability === 'Protosynthesis' || x.ability === 'Quark Drive') && rnd() < 0.85) x.paradox = pick(['atk', 'def', 'spa', 'spd', 'spe']);
    if (x.ability === 'Flash Fire' && rnd() < 0.85) { x.flash_fire = true; if (rnd() < 0.8) move = pick(['Flamethrower', 'Flare Blitz', 'Fire Fang']); }
    if (x.ability === 'Supreme Overlord') x.fallen = Math.floor(rnd() * 6);
  }
  const aStatus = rnd() < (move === 'Facade' ? 0.7 : 0.1) ? pick(['brn', 'psn', 'par']) : null;
  const aBoost = rnd() < 0.2 ? {atk: 1, def: 2, spa: -1} : {};
  const dBoost = rnd() < 0.2 ? {def: 1, spd: -2} : {};
  const w = pick(WEATHER), crit = rnd() < 0.15, dFull = rnd() < 0.7;
  const mk = (x) => ({name: x.species, species: x.species, item: x.item || '', ability: x.ability, moves: ['tackle'], nature: x.nature,
    evs: Object.assign({hp: 0, atk: 0, def: 0, spa: 0, spd: 0, spe: 0}, x.evs), ivs: {hp: 31, atk: 31, def: 31, spa: 31, spd: 31, spe: 31}, level: x.level, gender: 'M'});
  const b = new Battle({formatid: 'gen9customgame@@@!teampreview', seed: [1, 2, 3, 4], p1: {name: 'a', team: Teams.pack([mk(A)])}, p2: {name: 'b', team: Teams.pack([mk(D)])}});
  const atk = b.p1.active[0], def = b.p2.active[0];
  if (w) b.field.setWeather(w, atk); else b.field.clearWeather();
  b.field.clearTerrain();
  Object.assign(atk.boosts, {atk: 0, def: 0, spa: 0, spd: 0}, aBoost); Object.assign(def.boosts, {atk: 0, def: 0, spa: 0, spd: 0}, dBoost);
  if (aStatus) { atk.status = aStatus; atk.statusState = {id: aStatus}; }
  for (const [p, x] of [[atk, A], [def, D]]) {
    delete p.volatiles.protosynthesis; delete p.volatiles.quarkdrive;
    if (x.tera) p.terastallized = x.tera;
    if (x.paradox) { const id = x.ability === 'Protosynthesis' ? 'protosynthesis' : 'quarkdrive'; p.volatiles[id] = {id, target: p, bestStat: x.paradox, fromBooster: true}; }
    if (x.flash_fire) p.volatiles.flashfire = {id: 'flashfire', target: p};
    if (x.fallen) p.abilityState.fallen = x.fallen;
  }
  if (!dFull) def.hp = Math.max(1, def.maxhp - 1);
  const rolls = [];
  for (let r = 0; r < 16; r++) {
    b.random = () => r;
    const m = b.dex.getActiveMove(Dex.moves.get(move).id);
    m.willCrit = crit;
    b.setActiveMove(m, atk, def);
    b.singleEvent('ModifyType', m, null, atk, def, m, m);
    b.runEvent('ModifyMove', atk, def, m, m);
    const dmg = b.actions.getDamage(atk, def, m, true);
    rolls.push(dmg === false || dmg === undefined || dmg === null ? 0 : dmg);
  }
  const side = (x, status, boosts) => ({...x, status, boosts});
  cases.push({gen: 9, level: 100, atk: side(A, aStatus, aBoost), def: {...side(D, null, dBoost), full: dFull}, move, crit,
    weather: w ? PYW[w] : null, rolls});
}
fs.writeFileSync(outPath, JSON.stringify(cases));
console.log(outPath, cases.length, 'cases');
