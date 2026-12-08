// Dev tool: plays real battles in the local Pokemon Showdown sim between players with KNOWN spreads and writes
// the omniscient logs (exact HP for both sides, like the cached tournament replays) plus the truth.
// Usage: node tools/gen_truth_battles.js /path/to/pokemon-showdown out.json [players=6] [battlesPerPlayer=6] [seed=1] [gens=6,7,8] [teamsDir]
// With teamsDir (downloaded Smogon sample teams), players and opponents use every second team of each file: the
// ones tools/build_ev_spreads.py --holdout leaves out. Real spreads, which the random teams do not have.
const fs = require('fs');
const psDir = process.argv[2] || require('path').join(require('os').homedir(), 'pokemon-showdown');
const outPath = process.argv[3] || 'fixtures/ev_truth_battles.json';
const nPlayers = parseInt(process.argv[4] || '6', 10);
const perPlayer = parseInt(process.argv[5] || '6', 10);
let seed = parseInt(process.argv[6] || '1', 10);
const gens = (process.argv[7] || '6,7,8').split(',').map(Number);
const teamsDir = process.argv[8] || '';
const {BattleStream, getPlayerStreams} = require(psDir + '/dist/sim/battle-stream');
const {RandomPlayerAI} = require(psDir + '/dist/sim/tools/random-player-ai');
const {Teams} = require(psDir + '/dist/sim/teams');
const {Dex} = require(psDir + '/dist/sim');

const rnd = () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const pick = (a) => a[Math.floor(rnd() * a.length)];
const STATS = ['hp', 'atk', 'def', 'spa', 'spd', 'spe'];
// items mix: modelled ones, harmless ones, and some the calculator does not model (they must be skipped, never mis-used)
const ITEMS = ['', '', 'Leftovers', 'Choice Band', 'Choice Specs', 'Choice Scarf', 'Life Orb', 'Expert Belt', 'Assault Vest',
  'Eviolite', 'Heavy-Duty Boots', 'Rocky Helmet', 'Sitrus Berry', 'Lum Berry', 'Focus Sash', 'Black Sludge', 'Metronome', 'Occa Berry',
  'Charcoal', 'Mystic Water', 'Muscle Band', 'Wise Glasses', 'Air Balloon', 'Iron Ball', 'Utility Umbrella', 'Quick Claw'];

function spread() {
  const r = rnd();
  let [hp, def, spd, atk, spa, spe] = [0, 0, 0, 0, 0, 0];
  if (r < 0.5) [hp, def, spd] = pick([[252, 252, 4], [252, 4, 252], [252, 0, 0], [0, 0, 0], [248, 8, 252], [252, 128, 128], [4, 0, 0], [252, 252, 0], [252, 0, 252], [200, 100, 108]]);
  else { hp = 4 * Math.floor(rnd() * 64); def = 4 * Math.floor(rnd() * 64); spd = 4 * Math.floor(rnd() * 64); }
  while (hp + def + spd > 510) hp = Math.max(0, hp - 4);
  let left = 510 - hp - def - spd;
  atk = Math.min(252, 4 * Math.floor(rnd() * 64), left); left -= atk;
  spa = Math.min(252, 4 * Math.floor(rnd() * 64), left); left -= spa;
  spe = Math.min(252, 4 * Math.floor(rnd() * 64), left);
  return {hp, atk, def, spa, spd, spe};
}
const plain = (m) => m.exists && m.basePower > 0 && !m.isMax && !m.isZ && !m.isNonstandard && !m.multihit;

function randomMon(d, gen, speciesPool, movePool) {
  const sp = pick(speciesPool);
  const abil = Object.values(sp.abilities);
  const dmg = movePool.filter(plain);
  const moves = [pick(dmg).id, pick(dmg).id, pick(dmg).id, pick(movePool).id].filter((v, i, a) => a.indexOf(v) === i);
  return {name: sp.name, species: sp.name, item: pick(ITEMS), ability: pick(abil), moves,
    nature: pick(Dex.natures.all()).name, evs: spread(), ivs: {hp: 31, atk: 31, def: 31, spa: 31, spd: 31, spe: 31}, level: 100, gender: 'M'};
}
function randomTeam(d, gen, sp, mv) {
  const team = [], used = new Set();
  while (team.length < 6) { const m = randomMon(d, gen, sp, mv); if (used.has(m.species)) continue; used.add(m.species); team.push(m); }
  return team;
}

// Held-out sample teams of one generation, singles formats only
function sampleTeams(gen) {
  const out = [];
  for (const file of fs.readdirSync(teamsDir).sort()) {
    if (!file.startsWith('gen' + gen) || /lc|doubles|vgc|1v1|nationaldex/.test(file)) continue;
    JSON.parse(fs.readFileSync(teamsDir + '/' + file)).forEach((team, i) => {
      if (!(i % 2) || team.data.length !== 6) return;
      const first = (v) => Array.isArray(v) ? v[0] : v;
      out.push(team.data.map(m => ({name: m.species, species: m.species, item: first(m.item) || '', ability: first(m.ability) || '',
        moves: m.moves.map(first), nature: first(m.nature) || 'Serious', level: 100, gender: m.gender || '',
        evs: Object.assign({hp: 0, atk: 0, def: 0, spa: 0, spd: 0, spe: 0}, first(m.evs)),
        ivs: Object.assign({hp: 31, atk: 31, def: 31, spa: 31, spd: 31, spe: 31}, first(m.ivs))})));
    });
  }
  return out;
}

async function play(gen, t1, t2, battleSeed) {
  const streams = getPlayerStreams(new BattleStream());
  const p1 = new RandomPlayerAI(streams.p1, {seed: [battleSeed, 1, 2, 3]});
  const p2 = new RandomPlayerAI(streams.p2, {seed: [battleSeed, 4, 5, 6]});
  void p1.start(); void p2.start();
  const lines = [];
  const reading = (async () => { for await (const chunk of streams.omniscient) lines.push(chunk); })();
  void streams.omniscient.write(`>start ${JSON.stringify({formatid: `gen${gen}customgame@@@!teampreview`, seed: [battleSeed, 9, 9, 9]})}
>player p1 ${JSON.stringify({name: 'Target', team: Teams.pack(t1)})}
>player p2 ${JSON.stringify({name: 'Opp', team: Teams.pack(t2)})}`);
  const timer = setTimeout(() => void streams.omniscient.write('>forcetie'), 4000);
  await reading;
  clearTimeout(timer);
  return lines.join('\n');
}

(async () => {
  const out = {gens, players: []};
  for (const gen of gens) {
    const d = Dex.mod('gen' + gen);
    const species = d.species.all().filter(s => s.num > 0 && !s.isNonstandard && s.baseStats.hp > 1 && !s.battleOnly && !s.requiredItem
      && !s.requiredItems && !s.requiredMove && !/^(Arceus|Silvally|Zoroark|Zorua)/.test(s.name));
    const moves = d.moves.all().filter(m => m.exists && !m.isMax && !m.isZ && !m.isNonstandard && m.category !== 'Status' || ['swordsdance', 'recover', 'toxic', 'stealthrock', 'trickroom', 'tailwind', 'thunderwave', 'agility', 'icywind', 'willowisp', 'protect', 'roost', 'substitute', 'calmmind', 'quickattack', 'extremespeed', 'suckerpunch', 'bulletpunch', 'aquajet', 'machpunch', 'shadowsneak', 'icebeam', 'surf'].includes(m.id));
    const samples = teamsDir ? sampleTeams(gen) : [];
    for (let p = 0; p < nPlayers; p++) {
      const team = teamsDir ? samples[p % samples.length] : randomTeam(d, gen, species, moves);
      const player = {gen, team, battles: []};
      for (let b = 0; b < perPlayer; b++) {
        const opp = teamsDir ? pick(samples) : randomTeam(d, gen, species, moves);
        const log = await play(gen, team, opp, Math.floor(rnd() * 1e9));
        player.battles.push({log, opp: opp.map(m => m.species)});
      }
      out.players.push(player);
    }
    console.log('gen', gen, 'done');
  }
  fs.writeFileSync(outPath, JSON.stringify(out));
  console.log(outPath, fs.statSync(outPath).size, 'bytes', out.players.length, 'players');
  process.exit(0);
})();
