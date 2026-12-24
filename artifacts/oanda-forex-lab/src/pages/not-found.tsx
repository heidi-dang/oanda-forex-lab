import { Link } from 'wouter';
import { Brand } from '@/components/workspace-ui';

export default function NotFound() {
  return (
    <main className="dashboard-loading">
      <Brand />
      <div className="standalone-notice">
        <h1 className="not-found-title">Page not found</h1>
        <p>There is nothing at this address.</p>
        <Link href="/dashboard" className="button-primary" data-testid="link-not-found-overview">Go to Overview</Link>
      </div>
    </main>
  );
}
