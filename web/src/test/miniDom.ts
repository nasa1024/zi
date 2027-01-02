/**
 * Lightweight DOM shim for running React 19 `createRoot` tests in Vitest's `node` environment
 * without adding external DOM dependencies.
 */

type EventHandler = (event: FakeEvent) => void;

export class FakeEvent {
  type: string;
  bubbles: boolean;
  cancelable: boolean;
  defaultPrevented = false;
  target: unknown = null;
  currentTarget: unknown = null;
  returnValue: unknown = true;
  private propagationStopped = false;

  constructor(type: string, init?: { bubbles?: boolean; cancelable?: boolean }) {
    this.type = type;
    this.bubbles = init?.bubbles ?? false;
    this.cancelable = init?.cancelable ?? false;
  }

  preventDefault(): void {
    if (this.cancelable) {
      this.defaultPrevented = true;
    }
  }

  stopPropagation(): void {
    this.propagationStopped = true;
  }

  stopImmediatePropagation(): void {
    this.propagationStopped = true;
  }

  isPropagationStopped(): boolean {
    return this.propagationStopped;
  }
}

export class FakeNode {
  static readonly ELEMENT_NODE = 1;
  static readonly TEXT_NODE = 3;
  static readonly COMMENT_NODE = 8;
  static readonly DOCUMENT_NODE = 9;
  static readonly DOCUMENT_FRAGMENT_NODE = 11;

  readonly nodeType: number;
  readonly nodeName: string;
  ownerDocument: FakeDocument | null;
  parentNode: FakeNode | null = null;
  childNodes: FakeNode[] = [];
  protected listeners = new Map<string, Set<EventHandler>>();

  constructor(nodeType: number, nodeName: string, ownerDocument: FakeDocument | null) {
    this.nodeType = nodeType;
    this.nodeName = nodeName;
    this.ownerDocument = ownerDocument;
  }

  get firstChild(): FakeNode | null {
    return this.childNodes[0] ?? null;
  }

  get lastChild(): FakeNode | null {
    return this.childNodes[this.childNodes.length - 1] ?? null;
  }

  get nextSibling(): FakeNode | null {
    if (!this.parentNode) return null;
    const idx = this.parentNode.childNodes.indexOf(this);
    return idx >= 0 ? (this.parentNode.childNodes[idx + 1] ?? null) : null;
  }

  get previousSibling(): FakeNode | null {
    if (!this.parentNode) return null;
    const idx = this.parentNode.childNodes.indexOf(this);
    return idx > 0 ? (this.parentNode.childNodes[idx - 1] ?? null) : null;
  }

  get textContent(): string {
    return this.childNodes.map((child) => child.textContent).join('');
  }

  set textContent(value: string) {
    for (const child of this.childNodes) {
      child.parentNode = null;
    }
    this.childNodes = [];
    if (value !== '' && this.ownerDocument) {
      this.appendChild(this.ownerDocument.createTextNode(value));
    }
  }

  appendChild<T extends FakeNode>(child: T): T {
    if (child.parentNode) {
      child.parentNode.removeChild(child);
    }
    child.parentNode = this;
    this.childNodes.push(child);
    return child;
  }

  insertBefore<T extends FakeNode>(newNode: T, refNode: FakeNode | null): T {
    if (!refNode) {
      return this.appendChild(newNode);
    }
    if (newNode.parentNode) {
      newNode.parentNode.removeChild(newNode);
    }
    const idx = this.childNodes.indexOf(refNode);
    if (idx < 0) {
      return this.appendChild(newNode);
    }
    newNode.parentNode = this;
    this.childNodes.splice(idx, 0, newNode);
    return newNode;
  }

  removeChild<T extends FakeNode>(child: T): T {
    const idx = this.childNodes.indexOf(child);
    if (idx >= 0) {
      this.childNodes.splice(idx, 1);
      child.parentNode = null;
    }
    return child;
  }

  contains(other: FakeNode | null): boolean {
    let curr: FakeNode | null = other;
    while (curr) {
      if (curr === this) return true;
      curr = curr.parentNode;
    }
    return false;
  }

  addEventListener(type: string, listener: EventHandler): void {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(listener);
  }

  removeEventListener(type: string, listener: EventHandler): void {
    this.listeners.get(type)?.delete(listener);
  }

  dispatchEvent(event: FakeEvent): boolean {
    if (!event.target) {
      event.target = this;
    }
    const chain: FakeNode[] = [this];
    if (event.bubbles) {
      let parent = this.parentNode;
      while (parent) {
        chain.push(parent);
        parent = parent.parentNode;
      }
    }
    for (const node of chain) {
      event.currentTarget = node;
      const set = node.listeners.get(event.type);
      if (set) {
        for (const handler of Array.from(set)) {
          handler(event);
          if (event.isPropagationStopped()) break;
        }
      }
      if (event.isPropagationStopped()) break;
    }
    return !event.defaultPrevented;
  }
}

export class FakeTextNode extends FakeNode {
  private _data: string;

  constructor(data: string, ownerDocument: FakeDocument) {
    super(FakeNode.TEXT_NODE, '#text', ownerDocument);
    this._data = data;
  }

  get nodeValue(): string {
    return this._data;
  }

  set nodeValue(val: string) {
    this._data = String(val);
  }

  get data(): string {
    return this._data;
  }

  set data(val: string) {
    this._data = String(val);
  }

  override get textContent(): string {
    return this._data;
  }

  override set textContent(val: string) {
    this._data = String(val);
  }
}

export class FakeCommentNode extends FakeNode {
  data: string;

  constructor(data: string, ownerDocument: FakeDocument) {
    super(FakeNode.COMMENT_NODE, '#comment', ownerDocument);
    this.data = data;
  }

  override get textContent(): string {
    return '';
  }

  override set textContent(_val: string) {
    // Comments ignore textContent writes
  }
}

export class FakeElement extends FakeNode {
  readonly tagName: string;
  readonly namespaceURI = 'http://www.w3.org/1999/xhtml';
  readonly attributes = new Map<string, string>();
  readonly style: Record<string, string> = {};
  readonly dataset: Record<string, string> = {};
  tabIndex = -1;
  scrollTop = 0;
  scrollLeft = 0;
  scrollHeight = 0;
  clientHeight = 0;
  scrollWidth = 0;
  clientWidth = 0;
  selectionStart = 0;
  selectionEnd = 0;
  disabled = false;
  readOnly = false;
  type = '';
  oninput: unknown = null;
  onchange: unknown = null;
  onkeydown: unknown = null;
  onkeyup: unknown = null;
  onselect: unknown = null;
  onclick: unknown = null;
  onfocus: unknown = null;
  onblur: unknown = null;
  private _value = '';
  private _defaultValue = '';

  constructor(tagName: string, ownerDocument: FakeDocument) {
    const upper = tagName.toUpperCase();
    super(FakeNode.ELEMENT_NODE, upper, ownerDocument);
    this.tagName = upper;
  }

  get id(): string {
    return this.attributes.get('id') ?? '';
  }

  set id(val: string) {
    this.attributes.set('id', String(val));
  }

  get className(): string {
    return this.attributes.get('class') ?? '';
  }

  set className(val: string) {
    this.attributes.set('class', String(val));
  }

  get value(): string {
    return this._value;
  }

  set value(val: string) {
    this._value = String(val);
  }

  get defaultValue(): string {
    return this._defaultValue;
  }

  set defaultValue(val: string) {
    this._defaultValue = String(val);
    this._value = String(val);
  }

  setAttribute(name: string, value: string): void {
    this.attributes.set(name.toLowerCase(), String(value));
  }

  getAttribute(name: string): string | null {
    return this.attributes.get(name.toLowerCase()) ?? null;
  }

  removeAttribute(name: string): void {
    this.attributes.delete(name.toLowerCase());
  }

  hasAttribute(name: string): boolean {
    return this.attributes.has(name.toLowerCase());
  }

  focus(): void {
    if (this.ownerDocument) {
      this.ownerDocument.activeElement = this;
    }
  }

  blur(): void {
    if (this.ownerDocument && this.ownerDocument.activeElement === this) {
      this.ownerDocument.activeElement = this.ownerDocument.body;
    }
  }

  setSelectionRange(start: number, end: number): void {
    this.selectionStart = start;
    this.selectionEnd = end;
  }

  scrollTo(): void {
    // No-op in test shim
  }

  getBoundingClientRect(): {
    top: number;
    left: number;
    right: number;
    bottom: number;
    width: number;
    height: number;
  } {
    return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 };
  }

  querySelector(selector: string): FakeElement | null {
    return this.querySelectorAll(selector)[0] ?? null;
  }

  querySelectorAll(selector: string): FakeElement[] {
    const matches: FakeElement[] = [];
    const matchNode = (el: FakeElement): boolean => {
      if (selector.startsWith('.')) {
        const cls = selector.slice(1);
        return el.className.split(/\s+/).includes(cls);
      }
      if (selector.startsWith('#')) {
        return el.id === selector.slice(1);
      }
      return el.tagName.toLowerCase() === selector.toLowerCase();
    };
    const walk = (node: FakeNode): void => {
      for (const child of node.childNodes) {
        if (child instanceof FakeElement) {
          if (matchNode(child)) matches.push(child);
          walk(child);
        }
      }
    };
    walk(this);
    return matches;
  }
}

export class FakeDocument extends FakeNode {
  readonly defaultView: FakeWindow;
  readonly documentElement: FakeElement;
  readonly head: FakeElement;
  readonly body: FakeElement;
  activeElement: FakeElement | null = null;
  title = '';
  oninput: unknown = null;
  onchange: unknown = null;
  onselect: unknown = null;
  onkeydown: unknown = null;
  onkeyup: unknown = null;
  onclick: unknown = null;

  constructor(defaultView: FakeWindow) {
    super(FakeNode.DOCUMENT_NODE, '#document', null);
    this.defaultView = defaultView;
    this.documentElement = new FakeElement('html', this);
    this.head = new FakeElement('head', this);
    this.body = new FakeElement('body', this);
    this.documentElement.appendChild(this.head);
    this.documentElement.appendChild(this.body);
    this.appendChild(this.documentElement);
    this.activeElement = this.body;
  }

  createElement(tagName: string): FakeElement {
    return new FakeElement(tagName, this);
  }

  createElementNS(_ns: string, tagName: string): FakeElement {
    return new FakeElement(tagName, this);
  }

  createTextNode(data: string): FakeTextNode {
    return new FakeTextNode(data, this);
  }

  createComment(data: string): FakeCommentNode {
    return new FakeCommentNode(data, this);
  }

  getElementById(id: string): FakeElement | null {
    return this.documentElement.querySelector(`#${id}`);
  }
}

export class FakeMemoryStorage implements Storage {
  private readonly store = new Map<string, string>();

  get length(): number {
    return this.store.size;
  }

  clear(): void {
    this.store.clear();
  }

  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }

  key(index: number): string | null {
    return Array.from(this.store.keys())[index] ?? null;
  }

  removeItem(key: string): void {
    this.store.delete(key);
  }

  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }
}

export class FakeWindow {
  readonly document: FakeDocument;
  readonly localStorage: FakeMemoryStorage;
  readonly navigator = { userAgent: 'node-test' };
  readonly location = { href: 'http://localhost/', pathname: '/', search: '', hash: '' };
  readonly HTMLIFrameElement = class HTMLIFrameElement extends FakeElement {};
  readonly HTMLElement = FakeElement;
  readonly Element = FakeElement;
  readonly Node = FakeNode;
  readonly Event = FakeEvent;
  private readonly listeners = new Map<string, Set<EventHandler>>();

  constructor() {
    this.document = new FakeDocument(this);
    this.localStorage = new FakeMemoryStorage();
  }

  get window(): this {
    return this;
  }

  get self(): this {
    return this;
  }

  addEventListener(type: string, listener: EventHandler): void {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(listener);
  }

  removeEventListener(type: string, listener: EventHandler): void {
    this.listeners.get(type)?.delete(listener);
  }

  dispatchEvent(event: FakeEvent): boolean {
    if (!event.target) {
      event.target = this;
    }
    event.currentTarget = this;
    const set = this.listeners.get(event.type);
    if (set) {
      for (const handler of Array.from(set)) {
        handler(event);
      }
    }
    return !event.defaultPrevented;
  }

  setTimeout = globalThis.setTimeout.bind(globalThis);
  clearTimeout = globalThis.clearTimeout.bind(globalThis);
  setInterval = globalThis.setInterval.bind(globalThis);
  clearInterval = globalThis.clearInterval.bind(globalThis);
  requestAnimationFrame(cb: (time: number) => void): number {
    return Number(globalThis.setTimeout(() => cb(Date.now()), 0));
  }
  cancelAnimationFrame(id: number): void {
    globalThis.clearTimeout(id);
  }
  matchMedia(): {
    matches: boolean;
    media: string;
    addEventListener: () => void;
    removeEventListener: () => void;
  } {
    return {
      matches: false,
      media: '',
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    };
  }
}

export interface InstalledMiniDom {
  window: FakeWindow;
  document: FakeDocument;
  container: FakeElement;
  cleanup: () => void;
}

export function installMiniDom(): InstalledMiniDom {
  const win = new FakeWindow();
  const container = win.document.createElement('div');
  win.document.body.appendChild(container);

  const globals = globalThis as Record<string, unknown>;
  const keys = [
    'window',
    'document',
    'localStorage',
    'Node',
    'Element',
    'HTMLElement',
    'HTMLTextAreaElement',
    'HTMLInputElement',
    'Event',
    'IS_REACT_ACT_ENVIRONMENT',
  ] as const;

  const previous = new Map<string, { exists: boolean; value: unknown }>();
  for (const key of keys) {
    previous.set(key, { exists: key in globals, value: globals[key] });
  }

  globals.window = win;
  globals.document = win.document;
  globals.localStorage = win.localStorage;
  globals.Node = FakeNode;
  globals.Element = FakeElement;
  globals.HTMLElement = FakeElement;
  globals.HTMLTextAreaElement = FakeElement;
  globals.HTMLInputElement = FakeElement;
  globals.Event = FakeEvent;
  globals.IS_REACT_ACT_ENVIRONMENT = true;

  return {
    window: win,
    document: win.document,
    container,
    cleanup: () => {
      for (const key of keys) {
        const prev = previous.get(key);
        if (!prev || !prev.exists) {
          delete globals[key];
        } else {
          globals[key] = prev.value;
        }
      }
    },
  };
}

/**
 * Simulates typing a new value into a React-controlled textarea in FakeDom.
 */
export function setTextareaValueAndDispatchInput(textarea: FakeElement, nextValue: string): void {
  const setter = Object.getOwnPropertyDescriptor(FakeElement.prototype, 'value')?.set;
  if (setter) {
    setter.call(textarea, nextValue);
  } else {
    textarea.value = nextValue;
  }
  const event = new FakeEvent('input', { bubbles: true, cancelable: true });
  textarea.dispatchEvent(event);
}
