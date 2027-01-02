'use client';

import type { MonthDay, MonthOption, MonthResult } from '@/lib/api';

const money = (n: number, cur: string) => `${Math.round(n).toLocaleString('pl-PL')} ${cur}`;

const day = (iso: string) =>
  new Date(`${iso}T12:00:00`).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' });

function hours(min: number) {
  const m = min % 60;
  return `${Math.floor(min / 60)}h${m ? ` ${m}m` : ''}`;
}

const stops = (n: number) => (n === 0 ? 'direct' : `${n} stop${n > 1 ? 's' : ''}`);

function Row({ opt, cur, home, onPick }: { opt: MonthOption; cur: string; home: string; onPick: (dep: string, ret: string) => void }) {
  const saves = opt.savings_vs_home;
  return (
    <div
      className={`rounded-lg border px-4 py-3 bg-white dark:bg-gray-800 ${
        opt.is_home ? 'border-dashed border-gray-400 dark:border-gray-500' : 'border-gray-200 dark:border-gray-700'
      }`}
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span className="font-mono text-lg font-bold text-gray-900 dark:text-white w-12">{opt.origin}</span>
        <span className="text-gray-900 dark:text-white font-medium">
          {day(opt.depart)} → {day(opt.return_date)}
        </span>
        <span className="text-sm text-gray-500 dark:text-gray-400">{opt.days} days</span>
        {saves !== null && !opt.is_home && Math.round(saves) !== 0 && (
          <span
            className={`text-sm font-medium px-2 py-0.5 rounded ${
              saves > 0
                ? 'bg-green-100 text-green-800 dark:bg-green-900/40 dark:text-green-300'
                : 'bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300'
            }`}
          >
            {saves > 0 ? `saves ${money(saves, cur)}` : `costs ${money(-saves, cur)} more`}
          </span>
        )}
        <span className="ml-auto text-lg font-semibold text-gray-900 dark:text-white">{money(opt.total, cur)}</span>
      </div>

      <div className="mt-1 text-sm text-gray-600 dark:text-gray-400">
        {opt.is_home
          ? `Return ticket from ${home}.`
          : `${money(opt.ticket_price, cur)} return ticket + about ${money(opt.transfer_price, cur)} for the ${opt.transfer_kind} to ${opt.origin_city} and back.`}
        {opt.outbound && (
          <>
            {' '}
            Way out: {opt.outbound.route}, {opt.outbound.airlines.join(' + ')}, {stops(opt.outbound.stops)}, {hours(opt.outbound.duration_min)}.
          </>
        )}
        {!opt.checked && (
          <span className="text-amber-700 dark:text-amber-400"> Calendar price, not rechecked for these exact dates.</span>
        )}
      </div>
      {opt.quicker && (
        <div className="mt-1 text-sm text-gray-600 dark:text-gray-400">
          Quicker on the same dates: {money(opt.quicker.total, cur)} in total, {opt.quicker.route}, {hours(opt.quicker.duration_min)}.
        </div>
      )}
      {opt.slower && (
        <div className="mt-1 text-sm text-gray-600 dark:text-gray-400">
          {money(opt.total - opt.slower.total, cur)} cheaper but slower on the same dates: {money(opt.slower.total, cur)} in total,{' '}
          {opt.slower.route}, {hours(opt.slower.duration_min)}.
        </div>
      )}
      <div className="mt-2 flex flex-wrap gap-4 text-sm">
        {opt.url && (
          <a href={opt.url} target="_blank" rel="noopener noreferrer" className="text-indigo-600 dark:text-indigo-400 hover:underline">
            Open in Google Flights
          </a>
        )}
        {opt.home_link && !opt.is_home && (
          <a href={opt.home_link} target="_blank" rel="noopener noreferrer" className="text-indigo-600 dark:text-indigo-400 hover:underline">
            Check {home} on these dates
          </a>
        )}
        <button
          type="button"
          onClick={() => onPick(opt.depart, opt.return_date)}
          className="text-indigo-600 dark:text-indigo-400 hover:underline cursor-pointer"
        >
          Compare all airports on these dates
        </button>
      </div>
    </div>
  );
}

function DayGrid({ days, cur, onPick }: { days: MonthDay[]; cur: string; onPick: (dep: string, ret: string) => void }) {
  if (!days.length) return null;
  const totals = days.map((d) => d.total).sort((a, b) => a - b);
  const cheap = totals[Math.floor((totals.length - 1) * 0.2)];
  const pad = (new Date(`${days[0].depart}T12:00:00`).getDay() + 6) % 7;
  // Keep weekdays aligned when a day has no price.
  const first = new Date(`${days[0].depart}T12:00:00`);
  const last = new Date(`${days[days.length - 1].depart}T12:00:00`);
  const byDay = new Map(days.map((d) => [d.depart, d]));
  const cells: (MonthDay | null)[] = Array(pad).fill(null);
  for (const d = new Date(first); d <= last; d.setDate(d.getDate() + 1)) {
    const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    cells.push(byDay.get(iso) ?? null);
  }
  return (
    <div className="mt-6">
      <h3 className="font-semibold text-gray-900 dark:text-white">Cheapest total by departure day</h3>
      <p className="text-sm text-gray-500 dark:text-gray-400 mb-2">
        Calendar prices in {cur}, including getting to the airport. Click a day to compare all airports on those dates.
      </p>
      <div className="grid grid-cols-7 gap-1 text-center">
        {['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((w) => (
          <div key={w} className="text-xs text-gray-500 dark:text-gray-400">{w}</div>
        ))}
        {cells.map((c, i) =>
          c ? (
            <button
              key={c.depart}
              type="button"
              onClick={() => onPick(c.depart, c.return_date)}
              title={`${day(c.depart)} → ${day(c.return_date)} (${c.days} days) from ${c.origin}`}
              className={`rounded border py-1 cursor-pointer hover:border-indigo-500 ${
                c.total <= cheap
                  ? 'border-green-400 bg-green-50 dark:border-green-700 dark:bg-green-900/30'
                  : 'border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-800'
              }`}
            >
              <div className="text-xs text-gray-500 dark:text-gray-400">{Number(c.depart.slice(8))}</div>
              <div className="text-sm font-medium text-gray-900 dark:text-white">{Math.round(c.total)}</div>
              <div className="text-[11px] text-gray-500 dark:text-gray-400">{c.origin} · {c.days}d</div>
            </button>
          ) : (
            <div key={`empty-${i}`} />
          ),
        )}
      </div>
    </div>
  );
}

export default function MonthResults({ result, onPick }: { result: MonthResult; onPick: (dep: string, ret: string) => void }) {
  const cur = result.currency;
  const best = result.options.find((o) => o.checked && !o.is_home);
  const home = result.home_option;
  const byReason = new Map<string, string[]>();
  for (const [origin, why] of Object.entries(result.missing_reasons)) {
    byReason.set(why, [...(byReason.get(why) ?? []), origin]);
  }
  const missing = [...byReason].map(([why, origins]) => `${origins.join(', ')} (${why})`).join('; ');

  let headline: string;
  if (!result.options.length) headline = 'No return tickets found for this month.';
  else if (!home) headline = `No price found from ${result.home}, so savings can't be compared.`;
  else if (best && (best.savings_vs_home ?? 0) > 0)
    headline = `${best.slower ? 'Best deal' : 'Cheapest'}: ${best.origin_city} (${best.origin}), ${day(best.depart)} to ${day(best.return_date)}, ${money(best.total, cur)} in total. That's ${money(best.savings_vs_home!, cur)} less than the best dates from ${result.home}.`;
  else headline = `Cheapest: ${result.home}, ${day(home.depart)} to ${day(home.return_date)}, ${money(home.total, cur)}. No checked airport beats it.`;

  return (
    <section className="mt-6">
      <p className="text-lg text-gray-900 dark:text-white mb-1">{headline}</p>
      {best && home && (
        <p className="text-sm text-gray-600 dark:text-gray-400 mb-3">
          Savings compare ordinary return tickets. Google&apos;s Cheapest tab may list a lower fare from {result.home} made of separate
          tickets, which would shrink the saving.
          {best.home_link && (
            <>
              {' '}
              <a href={best.home_link} target="_blank" rel="noopener noreferrer" className="text-indigo-600 dark:text-indigo-400 hover:underline">
                Check {result.home} for {day(best.depart)} to {day(best.return_date)}
              </a>
              .
            </>
          )}
        </p>
      )}
      <div className="flex flex-col gap-2">
        {result.options.map((o) => (
          <Row key={`${o.origin}-${o.depart}-${o.return_date}`} opt={o} cur={cur} home={result.home} onPick={onPick} />
        ))}
      </div>
      <DayGrid days={result.days} cur={cur} onPick={onPick} />
      <p className="mt-4 text-xs text-gray-500 dark:text-gray-400">
        Every airport was priced for {result.base_length}-day trips.
        {result.lengths_checked.length > 1 && (
          <> {result.deep_origins.join(', ')} also for {result.lengths_checked.filter((n) => n !== result.base_length).join(', ')} days.</>
        )}{' '}
        Getting to the airport is an estimate; check that it connects before you book.
        {missing && <> Not shown: {missing}.</>}
        {result.failed_searches.length > 0 && <> {result.failed_searches.length} price requests failed, so some options may be missing.</>}{' '}
        Used {result.requests_used} SerpApi requests in {result.elapsed_s}s
        {result.requests_left !== null && <>, {result.requests_left} left this month</>}.
      </p>
    </section>
  );
}
