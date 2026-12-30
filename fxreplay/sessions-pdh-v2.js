// Sessions H/L + PDH/PDL + New York open, for FX Replay (FXR Script V2).
//
// - When a session closes, its high and low get a named line from the bar that made them. The level then runs on until price breaks it.
// - Everything is measured on the chart's own candles, so use 30 minutes or less: 09:30 New York is not on a 1H candle.
// - Hours are New York time, daylight saving included. To change hours or colors, edit the lines below.

indicator({ onMainPanel: true, format: 'inherit' });

const ASIA_HOURS = '1800-0200';
const LONDON_HOURS = '0300-0930';
const NY_HOURS = '0930-1600';
const DAY_START = 18 * 60; // The trading day starts at 18:00 New York time.

const ASIA_COLOR = '#4CAF50';
const LONDON_COLOR = '#00BCD4';
const NY_COLOR = '#FF9800';
const DAY_COLOR = '#DBDBDB';

const showAsia = input.bool('Asia', true);
const showLondon = input.bool('London', true);
const showNy = input.bool('New York', false);
const showDay = input.bool('PDH / PDL', true);
const showOpen = input.bool('New York open price', true);
const fullDay = input.bool('PDH / PDL from the full day', false);
const showNames = input.bool('Named lines', true);
const timeShift = input.int('Time correction (hours)', 0, { min: -24, max: 24 });

const MINUTE = 60000;
const DAY = 86400000;

// Kept between candles: everything known from closed candles, and the candle that is still forming.
var store = { state: null, lastCandle: null };

// Asks the engine to load enough candles for yesterday's session, also on a 1-minute chart.
ta.sma(close, 3000);

// ————— Time
const toMs = (t) => (t < 100000000000 ? t * 1000 : t);

// Daylight saving runs from the second Sunday of March to the first Sunday of November, 02:00 local time.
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
const hhmmToMinutes = (value) => parseInt(value.slice(0, 2), 10) * 60 + parseInt(value.slice(2, 4), 10);
const isInHours = (minute, hours) => {
  const from = hhmmToMinutes(hours);
  const to = hhmmToMinutes(hours.split('-')[1]);
  return from < to ? minute >= from && minute < to : minute >= from || minute < to;
};

// ————— Calculation. `step` returns a new state with one more candle in it.
const newRange = () => ({ open: false, since: 0, last: 0, hi: null, hiAt: 0, hiEnd: null, lo: null, loAt: 0, loEnd: null });
const newState = () => ({
  asia: newRange(), london: newRange(), ny: newRange(), today: newRange(), yesterday: newRange(),
  day: null, newDay: false, nyOpen: null, first: null,
});

const updateRange = (range, candleData, inside) => {
  if (inside) {
    if (!range.open || candleData.ms - range.since >= DAY) {
      Object.assign(range, newRange(), { open: true, since: candleData.ms });
    }
    if (range.hi === null || candleData.high > range.hi) { range.hi = candleData.high; range.hiAt = candleData.time; }
    if (range.lo === null || candleData.low < range.lo) { range.lo = candleData.low; range.loAt = candleData.time; }
    range.last = candleData.time;
    return;
  }
  range.open = false;
  if (range.hi !== null && range.hiEnd === null && candleData.high > range.hi) range.hiEnd = candleData.time;
  if (range.lo !== null && range.loEnd === null && candleData.low < range.lo) range.loEnd = candleData.time;
};

const step = (before, candleData) => {
  const s = JSON.parse(JSON.stringify(before));
  if (s.first === null) s.first = candleData.ms;
  const minute = nyMinute(candleData.ms);
  const day = Math.floor((nyTime(candleData.ms) - DAY_START * MINUTE) / DAY);
  s.newDay = false;
  if (s.day !== null && s.day !== day) {
    s.nyOpen = null;
    if (s.today.hi !== null) {
      s.yesterday = Object.assign({}, s.today, { open: false, hiEnd: null, loEnd: null });
      s.today = newRange();
      s.newDay = true;
    }
  }
  s.day = day;

  const inNy = isInHours(minute, NY_HOURS);
  if (minute === hhmmToMinutes(NY_HOURS)) s.nyOpen = candleData.open;
  updateRange(s.asia, candleData, isInHours(minute, ASIA_HOURS));
  updateRange(s.london, candleData, isInHours(minute, LONDON_HOURS));
  updateRange(s.ny, candleData, inNy);
  updateRange(s.today, candleData, fullDay || inNy);
  updateRange(s.yesterday, candleData, false);
  return s;
};

// ————— Drawing
// A range that began before the loaded candles could be wrong, so it is left out.
const isReady = (range, first) => !range.open && range.hi !== null && range.since > first;

const drawNames = (highName, lowName, range, first, lineColor, isShown) => {
  if (!isShown || !showNames || !isReady(range, first)) return;
  rectangle.create(range.hiAt, range.hi, range.last, range.hi, { color: lineColor, fillColor: 'rgba(0, 0, 0, 0)', text: highName });
  rectangle.create(range.loAt, range.lo, range.last, range.lo, { color: lineColor, fillColor: 'rgba(0, 0, 0, 0)', text: lowName });
};

const drawLevels = (highName, lowName, range, first, candleData, lineColor, isShown) => {
  const ready = isShown && isReady(range, first);
  const isAlive = (end) => ready && (end === null || end === candleData.time);
  plot(isAlive(range.hiEnd) ? range.hi : NaN, { title: highName, color: lineColor });
  plot(isAlive(range.loEnd) ? range.lo : NaN, { title: lowName, color: lineColor });
};

// ————— Main
const candleData = { time: time(0), ms: toMs(time(0)) + timeShift * 60 * MINUTE, open: open(0), high: high(0), low: low(0), close: close(0) };

if (store.state === null || (store.lastCandle !== null && candleData.time < store.lastCandle.time)) {
  store.state = newState();
  store.lastCandle = null;
}
if (store.lastCandle !== null && candleData.time > store.lastCandle.time) store.state = step(store.state, store.lastCandle);
const isNewBar = store.lastCandle === null || candleData.time > store.lastCandle.time;
store.lastCandle = candleData;

const before = store.state;
const now = step(before, candleData);

if (isNewBar) {
  // A session is named once, on the first candle after it closes.
  drawNames('Asia High', 'Asia Low', now.asia, now.first, ASIA_COLOR, showAsia && before.asia.open);
  drawNames('London High', 'London Low', now.london, now.first, LONDON_COLOR, showLondon && before.london.open);
  drawNames('NY High', 'NY Low', now.ny, now.first, NY_COLOR, showNy && before.ny.open);
  drawNames('PDH', 'PDL', now.yesterday, now.first, DAY_COLOR, showDay && now.newDay);
}

drawLevels('Asia High', 'Asia Low', now.asia, now.first, candleData, ASIA_COLOR, showAsia);
drawLevels('London High', 'London Low', now.london, now.first, candleData, LONDON_COLOR, showLondon);
drawLevels('NY High', 'NY Low', now.ny, now.first, candleData, NY_COLOR, showNy);
drawLevels('PDH', 'PDL', now.yesterday, now.first, candleData, DAY_COLOR, showDay);
plot(showOpen && now.nyOpen !== null ? now.nyOpen : NaN, { title: 'NY Open', color: NY_COLOR });
