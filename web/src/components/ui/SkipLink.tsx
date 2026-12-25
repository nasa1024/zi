import type { JSX, MouseEvent } from 'react';

export interface SkipLinkProps {
  targetId?: string;
  label?: string;
}

export default function SkipLink({
  targetId = 'main-content',
  label = '跳到正文',
}: SkipLinkProps): JSX.Element {
  const handleClick = (event: MouseEvent<HTMLAnchorElement>): void => {
    if (typeof document === 'undefined') return;
    const target = document.getElementById(targetId);
    if (!target) return;
    event.preventDefault();
    target.focus();
    if (typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'start' });
    }
  };

  return (
    <a
      href={`#${targetId}`}
      className="skip-link"
      onClick={handleClick}
    >
      {label}
    </a>
  );
}
