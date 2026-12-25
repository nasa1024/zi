import type { JSX, ReactNode } from 'react';

export type StatusBannerTone = 'ok' | 'err' | 'info' | 'plain' | 'custom';

export interface StatusBannerProps {
  tone?: StatusBannerTone;
  icon?: ReactNode;
  full?: boolean;
  className?: string;
  as?: 'div' | 'span';
  actions?: ReactNode;
  children: ReactNode;
}

const DEFAULT_ICONS: Record<StatusBannerTone, ReactNode> = {
  ok: '✓',
  err: '⚠',
  info: 'ℹ️',
  plain: null,
  custom: null,
};

function resolveBannerClass(tone: StatusBannerTone, full: boolean, className?: string): string {
  if (tone === 'custom') {
    return className ?? '';
  }
  const toneClass = tone === 'plain' ? '' : tone;
  return ['nf-msg', toneClass, full ? 'full' : '', className ?? ''].filter(Boolean).join(' ');
}

export function StatusBanner({
  tone = 'info',
  icon,
  full = false,
  className,
  as = 'div',
  actions,
  children,
}: StatusBannerProps): JSX.Element {
  const Tag = as;
  const resolvedIcon = icon === undefined ? DEFAULT_ICONS[tone] : icon;
  const containerClass = resolveBannerClass(tone, full, className);
  const liveProps =
    tone === 'err'
      ? { role: 'alert' as const }
      : {
          role: 'status' as const,
          'aria-live': 'polite' as const,
          'aria-atomic': true,
        };

  const content =
    tone === 'custom' ? (
      <>
        {resolvedIcon !== null && <span aria-hidden="true">{resolvedIcon}</span>}
        {children}
      </>
    ) : (
      <>
        {resolvedIcon !== null && <span aria-hidden="true">{resolvedIcon}</span>}
        <span>{children}</span>
      </>
    );

  if (actions !== undefined) {
    return (
      <Tag className={containerClass || undefined}>
        <span className="nf-msg-body" {...liveProps}>
          {content}
        </span>
        {actions}
      </Tag>
    );
  }

  return (
    <Tag className={containerClass || undefined} {...liveProps}>
      {content}
    </Tag>
  );
}

export interface LoadingStatusProps {
  className?: string;
  as?: 'div' | 'span';
  children: ReactNode;
}

export function LoadingStatus({
  className = 'nf-loading',
  as = 'div',
  children,
}: LoadingStatusProps): JSX.Element {
  const Tag = as;
  return (
    <Tag className={className} role="status" aria-live="polite" aria-atomic="true">
      <span className="nf-spin" aria-hidden="true" />
      <span>{children}</span>
    </Tag>
  );
}

export default StatusBanner;
