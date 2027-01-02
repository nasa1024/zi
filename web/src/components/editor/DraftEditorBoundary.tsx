import { useCallback, useState } from 'react';
import type { JSX } from 'react';
import ChapterEditor from './ChapterEditor';
import type { ChapterEditorProps } from './ChapterEditor';

export interface DraftEditorBoundaryProps extends Omit<ChapterEditorProps, 'text' | 'onChange'> {
  externalText: string;
  externalTextVersion: number;
  onTextChange: (value: string) => void;
}

/**
 * Owns high-frequency controlled keystroke text state for ChapterEditor so
 * typing updates stay scoped to the editor subtree without re-rendering
 * WritingWorkspacePage or its sibling panels.
 */
export default function DraftEditorBoundary({
  externalText,
  externalTextVersion,
  onTextChange,
  ...editorProps
}: DraftEditorBoundaryProps): JSX.Element {
  const [text, setText] = useState(externalText);
  const [appliedVersion, setAppliedVersion] = useState(externalTextVersion);

  if (appliedVersion !== externalTextVersion) {
    setAppliedVersion(externalTextVersion);
    setText(externalText);
  }

  const handleChange = useCallback((value: string): void => {
    setText(value);
    onTextChange(value);
  }, [onTextChange]);

  return (
    <ChapterEditor
      {...editorProps}
      text={text}
      onChange={handleChange}
    />
  );
}
