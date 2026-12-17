import React, { useEffect, useState } from 'react';
import api from '../lib/api';

interface StrategyBreakdown {
  spreadGain: number;
  standbyLoss: number;
  efficiencyLoss: number;
  wearCost: number;
  net: number;
}

interface StrategySection {
  label: string;
  summary: string;
  net: number | null;
}

interface ServedWindow {
  start: string;
  end: string;
  kwh: number;
  avgPrice: number;
}

interface MidnightCarry {
  kwh: number;
  cost: number;
  value: number;
  net: number;
  servedWindows: ServedWindow[];
}

interface DayStrategy {
  kind: 'charge_and_use' | 'export' | 'idle';
  verdict: string;
  currency: string;
  breakdown: StrategyBreakdown;
  breakEvenChargePrice: number | null;
  breakEvenDischargePrice: number | null;
  alternative: { label: string; costDifference: number } | null;
  horizonStart: string;
  horizonEnd: string;
  tomorrowPricesAvailable: boolean;
  endValuePerKwh: number;
  midnightChargeKwh: number;
  sections: StrategySection[];
  carry: MidnightCarry | null;
  carrySummary: string;
  carriedIn: StrategySection | null;
  mainCost: 'standby_loss' | 'efficiency_loss' | 'wear_cost';
  gridCharging: boolean;
}

export interface StrategyLogEntry {
  id: string;
  recordedAt: string;
  reasons: string[];
  changedSettings: string[];
  kind: DayStrategy['kind'];
  gridCharging: boolean;
  tomorrowPricesAvailable: boolean;
  strategy: DayStrategy;
  standbyBreakEvenPending: boolean;
  standbyBreakEven: number | null;
}

const REASON_LABELS: Record<string, string> = {
  first_plan_of_day: 'First plan of the day',
  tomorrow_prices_arrived: "Tomorrow's prices arrived",
  settings_changed: 'Settings changed',
  strategy_change: 'Strategy changed',
};

const MAIN_COST_LABELS: Record<DayStrategy['mainCost'], string> = {
  standby_loss: 'standby loss',
  efficiency_loss: 'conversion losses',
  wear_cost: 'battery wear',
};

const REFRESH_MS = 60000;

const fmt = (value: number, currency: string) => `≈ ${value.toFixed(2)} ${currency}`;

const horizonLabel = (start: string, end: string, from = 'Now') => {
  const startDate = new Date(start);
  const endDate = new Date(end);
  // A horizon ending at midnight reads as 24:00 of the day that ends
  const endsAtMidnight = endDate.getHours() === 0 && endDate.getMinutes() === 0;
  const lastMoment = endsAtMidnight ? new Date(endDate.getTime() - 60000) : endDate;
  const weekday =
    lastMoment.toDateString() === startDate.toDateString()
      ? ''
      : `${lastMoment.toLocaleDateString(undefined, { weekday: 'short' })} `;
  return `${from} → ${weekday}${endsAtMidnight ? '24:00' : endDate.toTimeString().slice(0, 5)}`;
};

const MainCostNote: React.FC<{ entry: StrategyLogEntry }> = ({ entry }) => {
  if (entry.kind !== 'idle') return null;
  return (
    <p className="mt-2 text-sm text-gray-600 dark:text-gray-400">
      Held back mostly by {MAIN_COST_LABELS[entry.strategy.mainCost]}.
      {entry.strategy.mainCost === 'standby_loss' && entry.standbyBreakEvenPending && ' Working out the break-even standby loss…'}
      {entry.strategy.mainCost === 'standby_loss' && entry.standbyBreakEven !== null &&
        ` Would charge if standby loss were ≤ ${entry.standbyBreakEven.toFixed(2)} kW.`}
    </p>
  );
};

const entryTitle = (entry: StrategyLogEntry) => {
  const time = new Date(entry.recordedAt);
  const day = time.toLocaleDateString(undefined, { weekday: 'short' });
  return `${day} ${time.toTimeString().slice(0, 5)}`;
};

const StrategyLogTimeline: React.FC<{ entries: StrategyLogEntry[] }> = ({ entries }) => {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = entries.find(e => e.id === selectedId) ?? null;
  if (entries.length === 0) return null;

  return (
    <div className="mt-4 max-w-2xl">
      <h3 className="text-lg font-semibold text-gray-900 dark:text-white">Strategy log</h3>
      <ul className="mt-2 space-y-1">
        {[...entries].reverse().map(entry => (
          <li key={entry.id}>
            <button
              type="button"
              onClick={() => setSelectedId(entry.id === selectedId ? null : entry.id)}
              className="w-full text-left text-sm text-gray-700 dark:text-gray-300 hover:underline"
            >
              <span className="font-medium">{entryTitle(entry)}</span> —{' '}
              {entry.reasons.map(r => REASON_LABELS[r] ?? r).join(', ')} — {entry.kind.replace(/_/g, ' ')}
              {entry.gridCharging ? ' (grid charging)' : ''}
            </button>
            {entry.changedSettings.length > 0 && (
              <p className="pl-4 text-xs text-gray-500 dark:text-gray-400">
                Changed: {entry.changedSettings.join(', ')}
              </p>
            )}
          </li>
        ))}
      </ul>
      {selected && (
        <div className="mt-3">
          <StrategyView strategy={selected.strategy} title={`Battery strategy at ${entryTitle(selected)}`} entry={selected} />
        </div>
      )}
    </div>
  );
};

const StrategyView: React.FC<{ strategy: DayStrategy; title?: string; entry?: StrategyLogEntry }> = ({
  strategy,
  title = 'Battery strategy',
  entry,
}) => {
  const [expanded, setExpanded] = useState(false);
  const { breakdown, currency } = strategy;
  const rows: [string, number][] = [
    ['Price spread gain', breakdown.spreadGain],
    ['Standby loss', -breakdown.standbyLoss],
    ['Conversion losses', -breakdown.efficiencyLoss],
    ['Battery wear', -breakdown.wearCost],
    ['Net', breakdown.net],
  ];
  const sections = strategy.carriedIn ? [strategy.carriedIn, ...strategy.sections] : strategy.sections;

  return (
    <div className="bg-white dark:bg-gray-800 rounded-lg shadow p-4 max-w-2xl">
      <h2 className="text-xl font-semibold text-gray-900 dark:text-white">{title}</h2>
      <p className="text-xs text-gray-500 dark:text-gray-400 mb-2">
        {horizonLabel(strategy.horizonStart, strategy.horizonEnd, entry && entryTitle(entry))}
      </p>
      <p className="text-gray-700 dark:text-gray-300">{strategy.verdict}</p>
      <p className="mt-2 text-gray-700 dark:text-gray-300">{strategy.carrySummary}</p>
      {entry && <MainCostNote entry={entry} />}
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        className="mt-2 text-sm text-blue-600 dark:text-blue-400 hover:underline"
      >
        {expanded ? 'Hide details' : 'Show details'}
      </button>
      {expanded && (
        <div className="mt-3 space-y-3 text-sm text-gray-700 dark:text-gray-300">
          {sections.map(section => (
            <div key={section.label}>
              <div className="flex justify-between gap-2 font-medium text-gray-900 dark:text-white">
                <span>{section.label}</span>
                {section.net !== null && <span>{fmt(section.net, currency)}</span>}
              </div>
              <p>{section.summary}</p>
              {section.label === 'Carried over midnight' && strategy.carry && strategy.carry.servedWindows.length > 0 && (
                <ul className="mt-1 list-disc pl-5">
                  {strategy.carry.servedWindows.map(w => (
                    <li key={`${w.start}-${w.end}`}>
                      Tonight&apos;s energy used {w.start}–{w.end}: {w.kwh.toFixed(1)} kWh, avoiding ≈{' '}
                      {w.avgPrice.toFixed(2)} {currency}/kWh
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ))}
          <table className="w-full">
            <tbody>
              {rows.map(([label, value]) => (
                <tr key={label}>
                  <td className="py-1">{label}</td>
                  <td className="py-1 text-right">{fmt(value, currency)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {strategy.breakEvenChargePrice !== null && (
            <p>Charging pays off below ≈ {strategy.breakEvenChargePrice.toFixed(2)} {currency}/kWh.</p>
          )}
          {strategy.breakEvenDischargePrice !== null && (
            <p>Discharging pays off above ≈ {strategy.breakEvenDischargePrice.toFixed(2)} {currency}/kWh.</p>
          )}
          {strategy.alternative && (
            <p>
              Compared with the alternative ({strategy.alternative.label.replace('_', ' ')}):{' '}
              {fmt(strategy.alternative.costDifference, currency)}.
            </p>
          )}
        </div>
      )}
    </div>
  );
};

export const DayStrategyCard: React.FC = () => {
  const [strategy, setStrategy] = useState<DayStrategy | null>(null);
  const [failed, setFailed] = useState(false);
  const [logEntries, setLogEntries] = useState<StrategyLogEntry[]>([]);
  const [logFailed, setLogFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const loadLog = () =>
      api
        .get('/api/strategy-log')
        .then(response => {
          if (cancelled) return;
          setLogEntries(response.data.entries);
          setLogFailed(false);
        })
        .catch(() => {
          if (!cancelled) setLogFailed(true);
        });
    const load = () => {
      loadLog();
      return api
        .get('/api/day-strategy')
        .then(response => {
          if (cancelled) return;
          setStrategy(response.data);
          setFailed(false);
        })
        .catch(error => {
          // 503 means no optimization has run yet; anything else is a real failure.
          // Keep showing the last strategy through a transient failure.
          if (cancelled) return;
          if (error?.response?.status === 503) {
            setStrategy(null);
            setFailed(false);
          } else {
            setFailed(true);
          }
        });
    };
    load();
    const interval = setInterval(load, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, []);

  if (failed && !strategy) {
    return (
      <div className="text-sm text-red-600 dark:text-red-400">Could not load the battery strategy.</div>
    );
  }
  if (!strategy) {
    return (
      <div className="bg-white dark:bg-gray-800 rounded-lg shadow p-4 text-sm text-gray-500 dark:text-gray-400">
        Working out the strategy…
      </div>
    );
  }

  return (
    <>
      <StrategyView strategy={strategy} />
      {logFailed && <p className="mt-2 text-sm text-red-600 dark:text-red-400">Could not load the strategy log.</p>}
      <StrategyLogTimeline entries={logEntries} />
    </>
  );
};

export default DayStrategyCard;
