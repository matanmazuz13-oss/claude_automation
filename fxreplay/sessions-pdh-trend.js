//@version=1
// Sessions H/L + PDH/PDL + New York open + trend panel, for FX Replay (FXR Script).
//
// - A line starts at the bar that made the level and stops at the bar that breaks it. Unbroken levels run to the right.
// - Everything is measured on the chart's own candles, so use 30 minutes or less: 09:30 New York is not on a 1H candle.
// - Hours are New York time, daylight saving included.
// - No SMT here: the FXR Script documentation has no way to read a second symbol.

init = () => {
  indicator({ onMainPanel: true, format: 'inherit' });

  input.bool('Asia', true, 'showAsia');
  input.str('Asia hours (New York time)', '1800-0200', 'asiaHours');
  input.color('Asia color', color.rgba(76, 175, 80, 1), 'asiaColor');
  input.bool('London', true, 'showLondon');
  input.str('London hours (New York time)', '0300-0930', 'londonHours');
  input.color('London color', color.rgba(0, 188, 212, 1), 'londonColor');
  input.bool('New York', false, 'showNy');
  input.str('New York hours (New York time)', '0930-1600', 'nyHours');
  input.color('New York color', color.rgba(255, 152, 0, 1), 'nyColor');
  input.bool('New York open price', true, 'showOpen');

  input.bool('PDH / PDL', true, 'showDay');
  input.bool('PDH / PDL from the full day', false, 'fullDay');
  input.str('Day starts at (New York time)', '1800', 'dayStart');
  input.color('PDH / PDL color', color.rgba(219, 219, 219, 1), 'dayColor');
  input.bool('Day separator', true, 'showSplit');

  input.int('Line width', 2, 'lineWidth', 1, 5, 1);
  input.bool('Names', true, 'showNames');
  input.bool('Trend panel', true, 'showTrend');
  input.int('Trend EMA length', 50, 'emaLength', 1, 500, 1);
  input.color('Trend panel text', color.white, 'trendColor');
  input.int('Time correction (hours)', 0, 'timeShift', -24, 24, 1);

  // Only used for the 4H trend while the chart has too few candles to calculate it.
  mtf.timeframe('240');
};

const MINUTE = 60000;
const DAY = 86400000;
const TRENDS = [{ name: '15M', minutes: 15 }, { name: '1H', minutes: 60 }, { name: '4H', minutes: 240 }];

let state = null; // Everything known from closed candles.
let current = null; // The candle that is still forming.
let drawn = {}; // What is on the chart now, by name.

// ————— Time
const toMs = (t) => (t < 100000000000 ? t * 1000 : t);

// Start of daylight saving (second Sunday of March) and its end (first Sunday of November), 02:00 local time.
const isNyDst = (ms) => {
  const year = new Date(ms).getUTCFullYear();
  const march = new Date(Date.UTC(year, 2, 1)).getUTCDay();
  const november = new Date(Date.UTC(year, 10, 1)).getUTCDay();
  const start = Date.UTC(year, 2, 8 + ((7 - march) % 7), 7);
  const end = Date.UTC(year, 10, 1 + ((7 - november) % 7), 6);
  return ms >= start && ms < end;
};
const nyTime = (ms) => ms - (isNyDst(ms) ? 4 : 5) * 60 * MINUTE;
const nyMinute = (ms) => Math.floor((((nyTime(ms) % DAY) + DAY) % DAY) / MINUTE);
const clock = (text) => parseInt(text.slice(0, 2), 10) * 60 + parseInt(text.slice(2, 4), 10);
const isInHours = (minute, hours) => {
  const from = clock(hours);
  const to = clock(hours.split('-')[1]);
  return from < to ? minute >= from && minute < to : minute >= from || minute < to;
};

// ————— Calculation. `step` adds one candle to a state.
const newRange = () => ({ open: false, since: 0, hi: null, hiAt: 0, hiEnd: null, lo: null, loAt: 0, loEnd: null });

const newState = () => ({
  asia: newRange(), london: newRange(), ny: newRange(), today: newRange(), yesterday: newRange(),
  day: null, nyOpen: null, nyOpenAt: 0, first: null,
  trends: TRENDS.map(() => ({ key: null, close: 0, count: 0, sum: 0, ema: 0 })),
});

const updateRange = (range, bar, inside) => {
  if (inside) {
    if (!range.open || bar.ms - range.since >= DAY) {
      Object.assign(range, newRange(), { open: true, since: bar.ms });
    }
    if (range.hi === null || bar.high > range.hi) { range.hi = bar.high; range.hiAt = bar.time; }
    if (range.lo === null || bar.low < range.lo) { range.lo = bar.low; range.loAt = bar.time; }
    return;
  }
  range.open = false;
  if (range.hi !== null && range.hiEnd === null && bar.high > range.hi) range.hiEnd = bar.time;
  if (range.lo !== null && range.loEnd === null && bar.low < range.lo) range.loEnd = bar.time;
};

const nextEma = (trend, length) => {
  if (trend.count + 1 < length) return null;
  if (trend.count + 1 === length) return (trend.sum + trend.close) / length;
  return trend.ema + (2 / (length + 1)) * (trend.close - trend.ema);
};

const updateTrend = (trend, bar, key, length) => {
  if (trend.key !== null && trend.key !== key) {
    const ema = nextEma(trend, length);
    trend.sum += trend.close;
    trend.count += 1;
    if (ema !== null) trend.ema = ema;
  }
  trend.key = key;
  trend.close = bar.close;
};

const step = (s, bar, inputs) => {
  if (s.first === null) s.first = bar.ms;
  const minute = nyMinute(bar.ms);
  const dayStart = clock(inputs.dayStart);
  const day = Math.floor((nyTime(bar.ms) - dayStart * MINUTE) / DAY);
  s.newDay = s.day !== null && s.day !== day;
  if (s.newDay) {
    s.nyOpen = null;
    if (s.today.hi !== null) {
      s.yesterday = Object.assign({}, s.today, { hiEnd: null, loEnd: null });
      s.today = newRange();
    }
  }
  s.day = day;

  const inNy = isInHours(minute, inputs.nyHours);
  if (minute === clock(inputs.nyHours)) { s.nyOpen = bar.open; s.nyOpenAt = bar.time; }
  updateRange(s.asia, bar, isInHours(minute, inputs.asiaHours));
  updateRange(s.london, bar, isInHours(minute, inputs.londonHours));
  updateRange(s.ny, bar, inNy);
  updateRange(s.today, bar, inputs.fullDay || inNy);
  updateRange(s.yesterday, bar, false);

  const minuteOfDay = (minute - dayStart + 1440) % 1440;
  TRENDS.forEach((tf, i) => {
    updateTrend(s.trends[i], bar, day * 1440 + Math.floor(minuteOfDay / tf.minutes) * tf.minutes, inputs.emaLength);
  });
};

// ————— Drawing. A drawing is replaced only when something about it changed.
const erase = (name) => {
  if (!drawn[name]) return;
  try { deleteDrawingById(drawn[name].id); } catch (error) { /* Already gone. */ }
  delete drawn[name];
};

const show = (name, key, create) => {
  if (drawn[name] && drawn[name].key === key) return;
  erase(name);
  drawn[name] = { key, id: create() };
};

const showLevel = (name, price, from, to, lineColor, style, inputs) => {
  const styles = { linecolor: lineColor, linewidth: inputs.lineWidth, linestyle: style, showLabel: inputs.showNames, textcolor: lineColor };
  show(name, [price, from, to].join('|'), () => (to === null
    ? horizontalRay(from, price, styles, name)
    : trendLine(newPoint(from, price), newPoint(to, price), styles, name)));
};

const showRange = (isShown, range, first, highName, lowName, lineColor, inputs) => {
  // A range that began before the loaded candles could be wrong, so it is left out.
  if (!isShown || range.hi === null || range.since <= first) {
    erase(highName);
    erase(lowName);
    return;
  }
  showLevel(highName, range.hi, range.hiAt, range.hiEnd, lineColor, 0, inputs);
  showLevel(lowName, range.lo, range.loAt, range.loEnd, lineColor, 0, inputs);
};

const trendOf = (index, trend, price, chartMinutes, inputs) => {
  if (chartMinutes > TRENDS[index].minutes) return '⚪ ' + TRENDS[index].name + ' Trend: —';
  let ema = nextEma(trend, inputs.emaLength);
  if (ema === null && TRENDS[index].minutes === 240) {
    try { ema = mtf.ema('close', inputs.emaLength, false); } catch (error) { ema = null; }
  }
  const known = typeof ema === 'number' && isFinite(ema) && ema > 0 && ema !== price;
  const word = !known ? '⚪ ' : price > ema ? '🟢 ' : '🔴 ';
  return word + TRENDS[index].name + ' Trend: ' + (!known ? '—' : price > ema ? 'BULLISH' : 'BEARISH');
};

const showDaySplit = (s, bar, inputs) => {
  if (!inputs.showSplit || !s.newDay) return;
  show('Day ' + s.day, 'day', () => verticalLine(bar.time, { linecolor: color.rgba(120, 123, 134, 0.6), linewidth: 1, linestyle: 1 }));
};

const draw = (s, bar, length, inputs) => {
  showRange(inputs.showAsia, s.asia, s.first, 'Asia High', 'Asia Low', inputs.asiaColor, inputs);
  showRange(inputs.showLondon, s.london, s.first, 'London High', 'London Low', inputs.londonColor, inputs);
  showRange(inputs.showNy, s.ny, s.first, 'NY High', 'NY Low', inputs.nyColor, inputs);
  showRange(inputs.showDay, s.yesterday, s.first, 'PDH', 'PDL', inputs.dayColor, inputs);

  if (inputs.showOpen && s.nyOpen !== null) showLevel('NY Open', s.nyOpen, s.nyOpenAt, null, inputs.nyColor, 2, inputs);
  else erase('NY Open');

  showDaySplit(s, bar, inputs);

  if (!inputs.showTrend) { erase('Trend'); return; }
  let top = bar.high;
  let gap = Infinity;
  for (let i = 1; i < Math.min(length, 60); i++) {
    if (isFinite(high(i))) top = Math.max(top, high(i));
    const width = toMs(time(i - 1)) - toMs(time(i));
    if (width > 0) gap = Math.min(gap, width);
  }
  const lines = s.trends.map((trend, i) => trendOf(i, trend, bar.close, gap / MINUTE, inputs)).join('\n');
  show('Trend', [bar.time, top, lines].join('|'), () => text(bar.time, top, { color: inputs.trendColor, fontsize: 14, bold: true, fixedSize: true }, lines));
};

// ————— Main
const readBar = (i, inputs) => ({
  time: time(i), ms: toMs(time(i)) + inputs.timeShift * 60 * MINUTE,
  open: openC(i), high: high(i), low: low(i), close: closeC(i),
});
const isValid = (bar) => [bar.ms, bar.open, bar.high, bar.low, bar.close].every((x) => typeof x === 'number' && isFinite(x));

// Starts over from the candles that are already loaded: on the first run, and after going back in time.
const rebuild = (length, now, inputs) => {
  Object.keys(drawn).forEach(erase);
  state = newState();
  let last = -Infinity;
  for (let i = length - 1; i >= 1; i--) {
    const bar = readBar(i, inputs);
    if (isValid(bar) && bar.time > last && bar.time < now) {
      step(state, bar, inputs);
      showDaySplit(state, bar, inputs);
      last = bar.time;
    }
  }
};

onTick = (length, _moment, _, ta, inputs) => {
  const bar = readBar(0, inputs);
  if (!isValid(bar)) return;

  if (current === null || bar.time < current.time) {
    rebuild(length, bar.time, inputs);
  } else if (bar.time > current.time) {
    const previous = readBar(1, inputs);
    if (isValid(previous) && previous.time > current.time) {
      rebuild(length, bar.time, inputs); // Candles were skipped.
    } else {
      step(state, isValid(previous) && previous.time === current.time ? previous : current, inputs);
    }
  }
  current = bar;

  const preview = JSON.parse(JSON.stringify(state));
  step(preview, bar, inputs);
  draw(preview, bar, length, inputs);
};
