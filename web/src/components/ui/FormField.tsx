import { useId } from 'react';
import type { CSSProperties, JSX, ReactNode } from 'react';

export interface FormFieldProps {
  label: ReactNode;
  required?: boolean;
  id?: string;
  full?: boolean;
  className?: string;
  style?: CSSProperties;
  children: (fieldId: string) => ReactNode;
}

export default function FormField({
  label,
  required = false,
  id,
  full = false,
  className,
  style,
  children,
}: FormFieldProps): JSX.Element {
  const generatedId = useId();
  const fieldId = id ?? generatedId;
  const classes = ['nf-field', full ? 'full' : '', className ?? ''].filter(Boolean).join(' ');

  return (
    <div className={classes} style={style}>
      <label htmlFor={fieldId}>
        {label}
        {required && <span className="req">*</span>}
      </label>
      {children(fieldId)}
    </div>
  );
}
