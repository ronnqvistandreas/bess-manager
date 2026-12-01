import React, { useEffect, useState } from 'react';
import api from '../lib/api';

interface StrategyBreakdown {
  spreadGain: number;
  standbyLoss: number;
  efficiencyLoss: number;
  wearCost: number;
  net: number;
}

interface DayStrategy {
  kind: 'charge_and_use' | 'export' | 'idle';
  verdict: string;
  currency: string;
  breakdown: StrategyBreakdown;
  breakEvenChargePrice: number | null;
  breakEvenDischargePrice: number | null;
  alternative: { label: string; costDifference: number } | null;
}

const fmt = (value: number, currency: string) => `≈ ${value.toFixed(2)} ${currency}`;

export const DayStrategyCard: React.FC = () => {
  const [strategy, setStrategy] = useState<DayStrategy | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .get('/api/day-strategy')
      .then(response => {
        if (!cancelled) setStrategy(response.data);
      })
      .catch(error => {
        // 503 means no optimization has run yet; anything else is a real failure
        if (cancelled) return;
        setStrategy(null);
        if (error?.response?.status !== 503) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (failed) {
    return (
      <div className="text-sm text-red-600 dark:text-red-400">Could not load today&apos;s strategy.</div>
    );
  }
  if (!strategy) return null;

  const { breakdown, currency } = strategy;
  const rows: [string, number][] = [
    ['Price spread gain', breakdown.spreadGain],
    ['Standby loss', -breakdown.standbyLoss],
    ['Conversion losses', -breakdown.efficiencyLoss],
    ['Battery wear', -breakdown.wearCost],
    ['Net', breakdown.net],
  ];

  return (
    <div className="bg-white dark:bg-gray-800 rounded-lg shadow p-4">
      <h2 className="text-xl font-semibold text-gray-900 dark:text-white mb-2">Today&apos;s strategy</h2>
      <p className="text-gray-700 dark:text-gray-300">{strategy.verdict}</p>
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        className="mt-2 text-sm text-blue-600 dark:text-blue-400 hover:underline"
      >
        {expanded ? 'Hide details' : 'Show details'}
      </button>
      {expanded && (
        <div className="mt-3 space-y-3 text-sm text-gray-700 dark:text-gray-300">
          <table className="w-full max-w-md">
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
