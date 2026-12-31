import type { JSX, ReactNode } from 'react';

export type ProgressMeterKind = 'progressbar' | 'meter';

type ProgressMeterNameProps =
  | { ariaLabel: string; ariaLabelledBy?: string }
  | { ariaLabel?: string; ariaLabelledBy: string };

export type ProgressMeterProps = ProgressMeterNameProps & {
  kind: ProgressMeterKind;
  value: number;
  min?: number;
  max?: number;
  valueText?: string;
  className?: string;
  fillClassName?: string;
  fillAs?: 'div' | 'span';
  children?: ReactNode;
};

export default function ProgressMeter({
  kind,
  value,
  min = 0,
  max = 100,
  valueText,
  ariaLabel,
  ariaLabelledBy,
  className,
  fillClassName,
  fillAs = 'span',
  children,
}: ProgressMeterProps): JSX.Element {
  const safeMin = Number.isFinite(min) ? min : 0;
  const safeMax = Number.isFinite(max) && max > safeMin ? max : safeMin + 100;
  const clampedValue = Math.min(safeMax, Math.max(safeMin, Number.isFinite(value) ? value : safeMin));
  const fillPercent = ((clampedValue - safeMin) / (safeMax - safeMin)) * 100;
  const FillTag = fillAs;

  return (
    <div
      className={className}
      role={kind}
      aria-valuenow={clampedValue}
      aria-valuemin={safeMin}
      aria-valuemax={safeMax}
      aria-valuetext={valueText}
      aria-label={ariaLabel}
      aria-labelledby={ariaLabelledBy}
    >
      <FillTag className={fillClassName} style={{ width: `${fillPercent}%` }} aria-hidden="true" />
      {children}
    </div>
  );
}
