'use client';

import { useMemo, useRef, useState, useSyncExternalStore } from 'react';
import {
  searchAltOrigins,
  searchMonth,
  type AltOriginOption,
  type AltOriginResult,
  type AltOriginLeg,
  type MonthResult,
} from '@/lib/api';
import MonthResults from './MonthResults';

const DEFAULT_HUBS = ['WAW', 'PRG', 'VIE', 'BUD', 'BER', 'FRA', 'MUC', 'AMS', 'CDG', 'LHR', 'ZRH', 'CPH', 'ARN', 'HEL', 'IST'];

// Read in the browser only: the page is prerendered, maybe in an earlier month.
const noSubscribe = () => () => {};
const currentMonth = () => {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
};

// This month and the next ten: about as far ahead as airlines sell.
function monthOptions(current: string) {
  if (!current) return [];
  const now = new Date(`${current}-01T12:00:00`);
  return Array.from({ length: 11 }, (_, i) => {
    const d = new Date(now.getFullYear(), now.getMonth() + i, 1);
    return {
      value: `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`,
      label: d.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' }),
    };
  });
}

function fmtMoney(n: number, cur: string) {
  return `${Math.round(n).toLocaleString('pl-PL')} ${cur}`;
}

function fmtDateTime(iso: string | null) {
  if (!iso) return '';
  const d = new Date(iso);
  return d.toLocaleString('en-GB', { weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
}

function fmtHours(h: number) {
  const hh = Math.floor(Math.abs(h));
  const mm = Math.round((Math.abs(h) - hh) * 60);
  return `${h < 0 ? '-' : ''}${hh}h${mm ? ` ${mm}m` : ''}`;
}

function LegRow({ leg, currency }: { leg: AltOriginLeg; currency: string }) {
  const icon = leg.kind === 'flight' ? '✈️' : leg.kind === 'train' ? '🚆' : '🚌';
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm py-1.5">
      <span className="w-5">{icon}</span>
      <span className="font-mono font-medium text-gray-900 dark:text-white">{leg.route}</span>
      {leg.kind === 'flight' ? (
        <span className="text-gray-600 dark:text-gray-400">
          {leg.airlines.join(', ')} · {leg.stops === 0 ? 'direct' : `${leg.stops} stop${leg.stops > 1 ? 's' : ''}`} ·{' '}
          {fmtDateTime(leg.depart)} → {fmtDateTime(leg.arrive)}
        </span>
      ) : (
        <span className="text-gray-600 dark:text-gray-400">
          {leg.kind} · about {fmtHours((leg.duration_min ?? 0) / 60)} · price estimated
        </span>
      )}
      <span className="ml-auto font-medium text-gray-900 dark:text-white">
        {leg.estimate ? '~' : ''}
        {fmtMoney(leg.price, currency)}
      </span>
      {leg.booking_url && (
        <a
          href={leg.booking_url}
          target="_blank"
          rel="noopener noreferrer"
          className="text-indigo-600 dark:text-indigo-400 hover:underline"
        >
          Book
        </a>
      )}
    </div>
  );
}

function OptionCard({ opt, currency, rank }: { opt: AltOriginOption; currency: string; rank: number }) {
  const [open, setOpen] = useState(rank === 0);
  const saves = opt.savings_vs_home;
  return (
    <div
      className={`rounded-lg border ${
        opt.is_home
          ? 'border-gray-400 dark:border-gray-500 border-dashed'
          : 'border-gray-200 dark:border-gray-700'
      } bg-white dark:bg-gray-800`}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="w-full flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-left cursor-pointer"
      >
        <span className="font-mono text-lg font-bold text-gray-900 dark:text-white w-12">{opt.origin}</span>
        <span className="text-gray-600 dark:text-gray-300 w-28">
          {opt.is_home ? 'Home airport' : opt.origin_city}
        </span>
        <span className="text-lg font-semibold text-gray-900 dark:text-white">{fmtMoney(opt.total, currency)}</span>
        {!opt.ordinary_tickets && (
          <span className="text-xs font-medium px-2 py-0.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300">
            separate tickets only
          </span>
        )}
        {saves !== null && !opt.is_home && (
          <span
            className={`text-sm font-medium px-2 py-0.5 rounded ${
              saves > 0
                ? 'bg-green-100 text-green-800 dark:bg-green-900/40 dark:text-green-300'
                : 'bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300'
            }`}
          >
            {saves > 0 ? `saves ${fmtMoney(saves, currency)}` : `costs ${fmtMoney(-saves, currency)} more`}
          </span>
        )}
        <span
          className={`text-sm ${
            !opt.is_home && (opt.extra_hours_vs_home ?? 0) >= 8
              ? 'text-amber-700 dark:text-amber-400 font-medium'
              : 'text-gray-500 dark:text-gray-400'
          }`}
        >
          {!opt.is_home && (opt.extra_hours_vs_home ?? 0) >= 8 ? '⚠ ' : ''}
          {fmtHours(opt.door_to_door_hours)} door to door
          {opt.extra_hours_vs_home !== null && !opt.is_home && (
            <> ({opt.extra_hours_vs_home >= 0 ? '+' : ''}{fmtHours(opt.extra_hours_vs_home)} vs home)</>
          )}
        </span>
        <span className="ml-auto text-gray-400">{open ? '▲' : '▼'}</span>
      </button>
      {open && (
        <div className="px-4 pb-3 border-t border-gray-100 dark:border-gray-700">
          {opt.legs.map((leg, i) => (
            <LegRow key={i} leg={leg} currency={currency} />
          ))}
          {opt.warnings.length > 0 && (
            <ul className="mt-2 text-xs text-amber-700 dark:text-amber-400 list-disc pl-5">
              {opt.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
          {opt.self_transfer_deal && (
            <div className="mt-3 pt-2 border-t border-gray-100 dark:border-gray-700">
              <div className="text-sm font-medium text-gray-900 dark:text-white">
                With separate tickets: {fmtMoney(opt.self_transfer_deal.total, currency)} in{' '}
                {fmtHours(opt.self_transfer_deal.door_to_door_hours)}{' '}
                <span className="font-normal text-gray-500 dark:text-gray-400">
                  ({fmtMoney(opt.total - opt.self_transfer_deal.total, currency)} less, no protection if you miss a connection)
                </span>
              </div>
              {opt.self_transfer_deal.legs.map((leg, i) => (
                <LegRow key={i} leg={leg} currency={currency} />
              ))}
            </div>
          )}
          {opt.faster && (
            <div className="mt-3 pt-2 border-t border-gray-100 dark:border-gray-700">
              <div className="text-sm font-medium text-gray-900 dark:text-white">
                Quicker option: {fmtMoney(opt.faster.total, currency)} in {fmtHours(opt.faster.door_to_door_hours)}{' '}
                <span className="font-normal text-gray-500 dark:text-gray-400">
                  ({fmtMoney(opt.faster.total - opt.total, currency)} more, {fmtHours(opt.door_to_door_hours - opt.faster.door_to_door_hours)} shorter)
                </span>
              </div>
              {opt.faster.legs.map((leg, i) => (
                <LegRow key={i} leg={leg} currency={currency} />
              ))}
              {opt.faster.warnings.filter((w) => !opt.warnings.includes(w)).length > 0 && (
                <ul className="mt-1 text-xs text-amber-700 dark:text-amber-400 list-disc pl-5">
                  {opt.faster.warnings
                    .filter((w) => !opt.warnings.includes(w))
                    .map((w) => (
                      <li key={w}>{w}</li>
                    ))}
                </ul>
              )}
            </div>
          )}
          {opt.google_url && (
            <a
              href={opt.google_url}
              target="_blank"
              rel="noopener noreferrer"
              className="mt-3 inline-block text-sm text-indigo-600 dark:text-indigo-400 hover:underline"
            >
              Check {opt.origin} on Google Flights (may show fares this search missed)
            </a>
          )}
        </div>
      )}
      {!open && opt.self_transfer_deal && (
        <div className="px-4 pb-2 -mt-1 text-xs text-gray-500 dark:text-gray-400">
          Separate tickets: {fmtMoney(opt.self_transfer_deal.total, currency)} in{' '}
          {fmtHours(opt.self_transfer_deal.door_to_door_hours)}
        </div>
      )}
      {!open && opt.faster && (
        <div className="px-4 pb-2 -mt-1 text-xs text-gray-500 dark:text-gray-400">
          Quicker: {fmtMoney(opt.faster.total, currency)} in {fmtHours(opt.faster.door_to_door_hours)}
        </div>
      )}
    </div>
  );
}

export default function HubsPage() {
  const [mode, setMode] = useState<'month' | 'dates'>('month');
  const [month, setMonth] = useState('');
  const [returnMonth, setReturnMonth] = useState('');
  const [minDays, setMinDays] = useState('10');
  const [maxDays, setMaxDays] = useState('14');
  const [monthResult, setMonthResult] = useState<MonthResult | null>(null);
  const thisMonth = useSyncExternalStore(noSubscribe, currentMonth, () => '');
  const months = useMemo(() => monthOptions(thisMonth), [thisMonth]);
  const [home, setHome] = useState('WRO');
  const [destination, setDestination] = useState('BKK');
  const [departure, setDeparture] = useState('');
  const [returnDate, setReturnDate] = useState('');
  const [hubs, setHubs] = useState<string[]>(DEFAULT_HUBS);
  const [maxHours, setMaxHours] = useState('');
  const [showMore, setShowMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<AltOriginResult | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const best = useMemo(() => result?.options.find((o) => !o.is_home) ?? null, [result]);

  // Runs one search at a time; a newer one cancels the older.
  async function runSearch(search: (signal: AbortSignal) => Promise<void>) {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setError(null);
    setLoading(true);
    try {
      await search(ctrl.signal);
    } catch (err) {
      if ((err as Error).name !== 'AbortError') setError((err as Error).message);
    } finally {
      if (abortRef.current === ctrl) setLoading(false);
    }
  }

  function compareDates(dep: string, ret: string) {
    setResult(null);
    return runSearch(async (signal) => {
      const r = await searchAltOrigins(
        {
          home: home.trim().toUpperCase(),
          destination: destination.trim().toUpperCase(),
          departure: dep,
          returnDate: ret || undefined,
          hubs,
          maxHours: maxHours ? Number(maxHours) : undefined,
        },
        signal,
      );
      setResult(r);
    });
  }

  function scanMonth() {
    setMonthResult(null);
    return runSearch(async (signal) => {
      const r = await searchMonth(
        {
          home: home.trim().toUpperCase(),
          destination: destination.trim().toUpperCase(),
          month,
          returnMonth: returnMonth || undefined,
          minDays: Number(minDays),
          maxDays: Number(maxDays),
          hubs,
        },
        signal,
      );
      setMonthResult(r);
    });
  }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (mode === 'month') {
      if (Number(maxDays) < Number(minDays)) {
        setError('The longest trip must be at least as long as the shortest.');
        return;
      }
      scanMonth();
    } else {
      compareDates(departure, returnDate);
    }
  }

  // From a month result: open the exact-date comparison for those dates.
  function pickDates(dep: string, ret: string) {
    setDeparture(dep);
    setReturnDate(ret);
    setMode('dates');
    window.scrollTo({ top: 0, behavior: 'smooth' });
    compareDates(dep, ret);
  }

  function switchMode(m: 'month' | 'dates') {
    if (m === mode) return;
    abortRef.current?.abort();
    setLoading(false);
    setError(null);
    setMode(m);
  }

  function toggleHub(h: string) {
    setHubs((prev) => (prev.includes(h) ? prev.filter((x) => x !== h) : [...prev, h]));
  }

  const input =
    'w-full rounded-md border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-800 px-3 py-2 text-gray-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-indigo-500';

  return (
    <main className="min-h-screen bg-gray-50 dark:bg-gray-900">
      <div className="container mx-auto px-4 py-6 max-w-4xl">
        <h2 className="text-2xl font-bold text-gray-900 dark:text-white">Cheapest departure airport</h2>
        <p className="text-gray-600 dark:text-gray-400 mt-1 mb-5">
          You know where you are going. This checks whether leaving from a bigger hub is cheaper once you count the
          bus, train or flight to get there.
        </p>

        <div className="inline-flex mb-3 rounded-md border border-gray-300 dark:border-gray-700 overflow-hidden">
          {([['month', 'Whole month'], ['dates', 'Exact dates']] as const).map(([m, label]) => (
            <button
              key={m}
              type="button"
              aria-pressed={mode === m}
              onClick={() => switchMode(m)}
              className={`px-4 py-1.5 text-sm font-medium cursor-pointer ${
                mode === m ? 'bg-indigo-600 text-white' : 'bg-white dark:bg-gray-800 text-gray-700 dark:text-gray-300'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <form onSubmit={submit} className="grid grid-cols-2 md:grid-cols-4 gap-3 bg-white dark:bg-gray-800 p-4 rounded-lg border border-gray-200 dark:border-gray-700">
          <label className="text-sm text-gray-700 dark:text-gray-300">
            Home airport
            <input className={input} value={home} onChange={(e) => setHome(e.target.value)} maxLength={3} required />
          </label>
          <label className="text-sm text-gray-700 dark:text-gray-300">
            Destination airport
            <input className={input} value={destination} onChange={(e) => setDestination(e.target.value)} maxLength={3} required />
          </label>
          {mode === 'dates' ? (
            <>
              <label className="text-sm text-gray-700 dark:text-gray-300">
                Departure
                <input type="date" className={input} value={departure} onChange={(e) => setDeparture(e.target.value)} required />
              </label>
              <label className="text-sm text-gray-700 dark:text-gray-300">
                Return (optional)
                <input type="date" className={input} value={returnDate} min={departure || undefined} onChange={(e) => setReturnDate(e.target.value)} />
              </label>
            </>
          ) : (
            <>
              <label className="text-sm text-gray-700 dark:text-gray-300">
                Leave in
                <select className={input} value={month} onChange={(e) => setMonth(e.target.value)} required>
                  <option value="">Pick a month</option>
                  {months.map((m) => (
                    <option key={m.value} value={m.value}>{m.label}</option>
                  ))}
                </select>
              </label>
              <label className="text-sm text-gray-700 dark:text-gray-300">
                Return in (optional)
                <select className={input} value={returnMonth} onChange={(e) => setReturnMonth(e.target.value)}>
                  <option value="">Any month</option>
                  {months.filter((m) => m.value >= month).map((m) => (
                    <option key={m.value} value={m.value}>{m.label}</option>
                  ))}
                </select>
              </label>
              <label className="text-sm text-gray-700 dark:text-gray-300">
                Shortest trip (days)
                <input type="number" min={1} max={60} className={input} value={minDays} onChange={(e) => setMinDays(e.target.value)} required />
              </label>
              <label className="text-sm text-gray-700 dark:text-gray-300">
                Longest trip (days)
                <input type="number" min={1} max={60} className={input} value={maxDays} onChange={(e) => setMaxDays(e.target.value)} required />
              </label>
            </>
          )}

          <div className="col-span-2 md:col-span-4">
            <div className="text-sm text-gray-700 dark:text-gray-300 mb-1.5">Hubs to check</div>
            <div className="flex flex-wrap gap-1.5">
              {DEFAULT_HUBS.map((h) => (
                <button
                  key={h}
                  type="button"
                  onClick={() => toggleHub(h)}
                  className={`font-mono text-xs px-2 py-1 rounded border cursor-pointer ${
                    hubs.includes(h)
                      ? 'bg-indigo-600 border-indigo-600 text-white'
                      : 'border-gray-300 dark:border-gray-600 text-gray-500 dark:text-gray-400'
                  }`}
                >
                  {h}
                </button>
              ))}
            </div>
          </div>

          {mode === 'dates' && (
            <div className="col-span-2 md:col-span-4">
              <button
                type="button"
                onClick={() => setShowMore((v) => !v)}
                className="text-sm text-indigo-600 dark:text-indigo-400 hover:underline cursor-pointer"
              >
                {showMore ? 'Hide more options' : 'More options'}
              </button>
              {showMore && (
                <label className="mt-2 block text-sm text-gray-700 dark:text-gray-300 max-w-xs">
                  Max journey time, door to door, each way (hours)
                  <input
                    type="number"
                    min={1}
                    max={96}
                    className={input}
                    value={maxHours}
                    placeholder="no limit"
                    onChange={(e) => setMaxHours(e.target.value)}
                  />
                </label>
              )}
            </div>
          )}

          <div className="col-span-2 md:col-span-4 flex items-center gap-3">
            <button
              type="submit"
              disabled={loading}
              className="px-5 py-2 rounded-md bg-indigo-600 hover:bg-indigo-700 disabled:opacity-60 text-white font-medium cursor-pointer"
            >
              {loading ? 'Searching…' : mode === 'month' ? 'Find cheapest dates' : 'Compare departures'}
            </button>
            {loading && (
              <span className="text-sm text-gray-500 dark:text-gray-400">
                Checking {hubs.length + 1} airports. This takes about {mode === 'month' || returnDate ? 'a minute' : '30 seconds'}.
              </span>
            )}
          </div>
        </form>

        {error && (
          <div className="mt-4 p-3 rounded-md bg-red-50 dark:bg-red-900/30 text-red-800 dark:text-red-300 text-sm">{error}</div>
        )}

        {mode === 'month' && monthResult && <MonthResults result={monthResult} onPick={pickDates} />}

        {mode === 'dates' && result && (
          <section className="mt-6">
            {result.bot_check && (
              <div className="mb-3 p-3 rounded-md bg-amber-50 dark:bg-amber-900/30 text-amber-800 dark:text-amber-300 text-sm">
                Google showed a bot check or kept returning blank pages, so the search stopped early and some airports are missing. Wait a while
                before searching again.
              </div>
            )}
            {best && result.home_option && best.savings_vs_home !== null && best.savings_vs_home > 0 ? (
              <p className="text-lg text-gray-900 dark:text-white mb-3">
                Leaving from <b>{best.origin_city} ({best.origin})</b> saves{' '}
                <b>{fmtMoney(best.savings_vs_home, result.currency)}</b> against flying from {result.home}.
              </p>
            ) : result.home_option ? (
              <p className="text-lg text-gray-900 dark:text-white mb-3">
                Flying from {result.home} is the cheapest option for these dates.
              </p>
            ) : (
              <p className="text-lg text-gray-900 dark:text-white mb-3">
                {result.missing_reasons?.[result.home] === 'Google search failed'
                  ? `The search from ${result.home} failed (Google didn't answer), so savings can't be compared. Try again in a few minutes.`
                  : `No price found from ${result.home} (${result.missing_reasons?.[result.home] ?? 'no result'}), so savings can't be compared.`}
              </p>
            )}

            <div className="flex flex-col gap-2">
              {result.options.map((o, i) => (
                <OptionCard key={o.origin} opt={o} currency={result.currency} rank={i} />
              ))}
            </div>

            <p className="mt-4 text-xs text-gray-500 dark:text-gray-400">
              {result.searches} searches in {result.elapsed_s}s.
              {result.max_hours ? ` Journeys capped at ${result.max_hours}h door to door each way.` : ''} Prices are Google Flights cheapest fares, return trips
              priced as two one-ways.
              {result.missing_origins.length > 0 && (
                <> No result for {result.missing_origins.map((o) => `${o} (${result.missing_reasons?.[o] ?? 'no result'})`).join(', ')}.</>
              )}
              {result.failed_searches.length > 0 && (
                <> {result.failed_searches.length} searches failed (Google rate limit); run again later to fill them in.</>
              )}
            </p>
          </section>
        )}
      </div>
    </main>
  );
}
