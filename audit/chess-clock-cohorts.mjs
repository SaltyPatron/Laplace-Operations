// Independent source audit for the clock reads in Laplace#2186 and #2187.
// node chess-clock-cohorts.mjs <Chess.com PGN archive directory> <piece boundary>
// NDJSON on stdout, selection counts on stderr. Only plain, fully clocked standard
// main lines with a fixed initial budget, no increment and no starting FEN qualify.
// Times are clock debits in tenths. There is no inference of attention or move quality.
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

const [, , dir, rawBoundary] = process.argv;
const boundary = Number(rawBoundary);
if (!dir || !Number.isInteger(boundary) || boundary < 2 || boundary >= 32) {
  throw Error('Usage: node chess-clock-cohorts.mjs <archive directory> <piece boundary 2..31>');
}

const seen = new Set();
const counts = { boundary, files: 0, records: 0 };
const count = key => { counts[key] = (counts[key] ?? 0) + 1; };
const men = board => board.replace(/[1-8/]/g, '').length;
const tag = /^\[(\w+) "([^"\r\n]*)"\]\r?$/gm;
const ply = /(\d+)(\.{1,3})\s+(\S+)\s+\{\[%clk (\d+):([0-5]\d):([0-5]\d)(?:\.(\d))?\]\}\s*/y;

function inspect(game) {
  const final = game.match(/^\[CurrentPosition "([prnbqkPRNBQK1-8/]+) ([wb]) /m);
  if (!final) return 'noFinalBoard';
  if (men(final[1]) > boundary) return 'aboveBoundary';
  const tags = Object.fromEntries(Array.from(game.matchAll(tag), m => [m[1], m[2]]));
  if (tags.FEN || tags.SetUp === '1' || (tags.Variant && tags.Variant !== 'Standard')) return 'otherStart';
  const key = tags.Link?.match(/^https?:\/\/(?:www\.)?chess\.com\/game\/live\/([a-z0-9-]+)\/?$/i)?.[1];
  if (!key) return 'noGameId';
  if (seen.has(key)) return 'duplicate';
  const control = tags.TimeControl?.match(/^([1-9]\d*)(?:\+0)?$/);
  if (!control) return 'otherControl';
  const ratings = [Number(tags.WhiteElo), Number(tags.BlackElo)];
  if (!ratings.every(x => Number.isSafeInteger(x) && x > 0)) return 'unknownRating';
  if (ratings[0] === ratings[1]) return 'equalRating';
  const lower = Number(ratings[1] < ratings[0]);
  const seconds = Number(control[1]);
  const clocks = [seconds * 10, seconds * 10];
  const before = [], after = [];
  let pieces = 32, n = 0, pair;
  const start = game.search(/^1\.\s/m);
  if (start < 0) return 'noMainLine';
  let offset = start;
  while (offset < game.length) {
    ply.lastIndex = offset;
    const m = ply.exec(game);
    if (!m) break;
    offset = ply.lastIndex;
    const side = n % 2;
    if (+m[1] !== Math.floor(n / 2) + 1 || m[2] !== (side ? '...' : '.')) return 'moveOrder';
    const clock = (+m[4] * 3600 + +m[5] * 60 + +m[6]) * 10 + Number(m[7] ?? 0);
    const debit = clocks[side] - clock;
    if (debit < 0) return 'clockGain';
    if (!side) pair = { pieces, prior: [...clocks], spent: [debit] };
    else {
      pair.spent.push(debit);
      // Both decisions in each pair must start on the same side of the boundary.
      if (pieces > boundary) before.push(pair);
      else if (pair.pieces <= boundary) after.push(pair);
    }
    clocks[side] = clock;
    if (m[3].includes('x')) pieces--;
    n++;
  }
  if (!['1-0', '0-1', '1/2-1/2'].includes(tags.Result) ||
      game.slice(offset).trim() !== tags.Result) return 'incompleteOrAnnotated';
  if (pieces !== men(final[1]) || final[2] !== (n % 2 ? 'b' : 'w')) return 'inconsistentFinalBoard';
  const pairs = Math.min(before.length, after.length);
  if (!pairs) return 'noPairedTurns';
  // Equal numbers of complete move pairs nearest the boundary, in this game.
  const total = segment => {
    const times = [0, 0];
    for (const row of segment) {
      times[0] += row.spent[lower];
      times[1] += row.spent[1 - lower];
    }
    return times;
  };
  seen.add(key);
  const prior = after[0].prior;
  console.log(JSON.stringify({
    key, seconds, lowerRating: ratings[lower], higherRating: ratings[1 - lower],
    pairs, enteringDs: [prior[lower], prior[1 - lower]],
    beforeDs: total(before.slice(-pairs)), afterDs: total(after.slice(0, pairs))
  }));
  return 'included';
}

for (const file of readdirSync(dir, { recursive: true }).filter(f => /\.pgn$/i.test(f)).sort()) {
  counts.files++;
  for (const game of readFileSync(join(dir, file), 'utf8').split(/(?=^\[Event ")/m)) {
    if (!game.trim()) continue;
    counts.records++;
    count(inspect(game));
  }
}
console.error(JSON.stringify(counts));
