import type { HTMLAttributes, JSX, ReactNode } from 'react';

export interface ScrollableRegionProps
  extends Omit<HTMLAttributes<HTMLDivElement>, 'role' | 'tabIndex' | 'aria-label'> {
  label: string;
  children?: ReactNode;
}

export default function ScrollableRegion({
  label,
  className,
  children,
  ...rest
}: ScrollableRegionProps): JSX.Element {
  const classes = className ? `scrollable-region ${className}` : 'scrollable-region';

  return (
    <div
      role="region"
      tabIndex={0}
      aria-label={label}
      className={classes}
      {...rest}
    >
      {children}
    </div>
  );
}
