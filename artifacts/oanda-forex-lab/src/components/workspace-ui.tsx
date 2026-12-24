import type { ReactNode } from 'react';
import { CircleAlert } from 'lucide-react';
import { Link } from 'wouter';

export type Tone = 'good' | 'neutral' | 'fault' | 'blue' | 'practice' | 'simulation';

export function Brand({ inverse = false }: { inverse?: boolean }) {
  return (
    <Link href="/" className={`brand ${inverse ? 'brand-inverse' : ''}`} data-testid="link-brand-home">
      <span className="brand-mark" aria-hidden="true"><span /><span /><span /></span>
      <span className="brand-type">
        <strong>OANDA</strong>
        <small>FOREX LAB</small>
      </span>
    </Link>
  );
}

export function StatusPill({ tone, children, testId }: { tone: Tone; children: ReactNode; testId?: string }) {
  return <span className={`status-pill status-${tone}`} data-testid={testId}><span className="status-dot" aria-hidden="true" />{children}</span>;
}

export function QueryNotice({ title, detail, onRetry, testId = 'notice' }: { title: string; detail: string; onRetry?: () => void; testId?: string }) {
  return (
    <div className="query-notice" role="status" data-testid={`status-${testId}`}>
      <CircleAlert size={18} aria-hidden="true" />
      <div><strong>{title}</strong><p>{detail}</p></div>
      {onRetry && <button type="button" className="text-button" onClick={onRetry} data-testid={`button-retry-${testId}`}>Retry</button>}
    </div>
  );
}

export function LoadingBlock({ lines = 2 }: { lines?: number }) {
  return (
    <div className="loading-block" role="status" aria-label="Loading status">
      {Array.from({ length: lines }, (_, index) => <span key={index} className={`skeleton skeleton-${index}`} />)}
    </div>
  );
}

export function PageHeading({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="dash-heading">
      <div><h1>{title}</h1><p>{children}</p></div>
      {aside}
    </div>
  );
}

/** A truthful "nothing is reported here" state. Never carries sample values. */
export function UnavailablePanel({ icon, title, children, action, testId }: { icon: ReactNode; title: string; children: ReactNode; action?: ReactNode; testId: string }) {
  return (
    <section className="unavailable" data-testid={`status-${testId}`}>
      <span className="unavailable-icon" aria-hidden="true">{icon}</span>
      <div className="unavailable-copy">
        <div className="unavailable-title"><h2>{title}</h2><StatusPill tone="neutral">Not available</StatusPill></div>
        <p>{children}</p>
        {action}
      </div>
    </section>
  );
}

export interface Fact {
  label: string;
  value: ReactNode;
  detail?: string;
  testId: string;
}

export function FactList({ facts }: { facts: Fact[] }) {
  return (
    <dl className="fact-list">
      {facts.map((fact) => (
        <div className="fact" key={fact.testId}>
          <dt>{fact.label}</dt>
          <dd><span className="fact-value" data-testid={fact.testId}>{fact.value}</span>{fact.detail && <small>{fact.detail}</small>}</dd>
        </div>
      ))}
    </dl>
  );
}
