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
}

const REFRESH_MS = 60000;

const fmt = (value: number, currency: string) => `≈ ${value.toFixed(2)} ${currency}`;

const horizonLabel = (start: string, end: string) => {
  const startDate = new Date(start);
  const endDate = new Date(end);
  // A horizon ending at midnight reads as 24:00 of the day that ends
  const endsAtMidnight = endDate.getHours() === 0 && endDate.getMinutes() === 0;
  const lastMoment = endsAtMidnight ? new Date(endDate.getTime() - 60000) : endDate;
  const weekday =
    lastMoment.toDateString() === startDate.toDateString()
      ? ''
      : `${lastMoment.toLocaleDateString(undefined, { weekday: 'short' })} `;
  return `Now → ${weekday}${endsAtMidnight ? '24:00' : endDate.toTimeString().slice(0, 5)}`;
};

export const DayStrategyCard: React.FC = () => {
  const [strategy, setStrategy] = useState<DayStrategy | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const load = () =>
      api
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
      <h2 className="text-xl font-semibold text-gray-900 dark:text-white">Battery strategy</h2>
      <p className="text-xs text-gray-500 dark:text-gray-400 mb-2">
        {horizonLabel(strategy.horizonStart, strategy.horizonEnd)}
      </p>
      <p className="text-gray-700 dark:text-gray-300">{strategy.verdict}</p>
      <p className="mt-2 text-gray-700 dark:text-gray-300">{strategy.carrySummary}</p>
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

export default DayStrategyCard;
