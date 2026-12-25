import { type ReactNode, useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { getGetCurrentSessionQueryKey, useLogoutOwner, type SessionStatus } from '@workspace/api-client-react';
import { FlaskConical, LayoutDashboard, LogOut, ScrollText, ShieldCheck, SlidersHorizontal } from 'lucide-react';
import { Link, useLocation } from 'wouter';
import { Brand, LoadingBlock, QueryNotice } from '@/components/workspace-ui';
import { useOwnerSession, useWorkspaceStatus } from '@/hooks/use-workspace';

const NAV = [
  { href: '/dashboard', label: 'Overview', icon: LayoutDashboard },
  { href: '/research', label: 'Research', icon: FlaskConical },
  { href: '/activity', label: 'Activity', icon: ScrollText },
  { href: '/controls', label: 'Controls', icon: SlidersHorizontal },
];

function WorkspaceNav({ variant }: { variant: 'sidebar' | 'mobile' }) {
  const [location] = useLocation();
  return (
    <nav className={`${variant}-nav`} aria-label="Workspace">
      {NAV.map(({ href, label, icon: Icon }) => (
        <Link
          key={href}
          href={href}
          className="workspace-link"
          aria-current={location === href ? 'page' : undefined}
          onClick={() => window.scrollTo({ top: 0, behavior: 'instant' })}
          data-testid={`link-${variant}-${label.toLowerCase()}`}
        >
          <Icon size={18} aria-hidden="true" /><span>{label}</span>
        </Link>
      ))}
    </nav>
  );
}

function ModeBar() {
  const { mode, modeLabel, engine, engineQuery, systemQuery } = useWorkspaceStatus();
  const engineLabel = engine ? engine.state : engineQuery.isLoading ? 'checking' : 'unconfirmed';
  return (
    <div className={`mode-bar mode-bar-${mode ?? 'unknown'}`} role="status">
      <strong data-testid="status-mode">{modeLabel}</strong>
      <span>Engine <b data-testid="status-mode-engine">{engineLabel}</b></span>
      {(engineQuery.isFetching || systemQuery.isFetching) && <small className="status-refreshing">Refreshing server state</small>}
    </div>
  );
}

export function WorkspaceShell({ title, children }: { title: string; children: ReactNode }) {
  const [, setLocation] = useLocation();
  const client = useQueryClient();
  const { session, csrfToken, request } = useOwnerSession();
  const logout = useLogoutOwner({ request });
  const [logoutError, setLogoutError] = useState('');
  const [signingOut, setSigningOut] = useState(false);

  useEffect(() => {
    const previous = document.title;
    document.title = `${title} | OANDA Forex Lab`;
    return () => { document.title = previous; };
  }, [title]);

  useEffect(() => {
    if (session.data && !session.data.authenticated) setLocation('/sign-in', { replace: true });
  }, [session.data, setLocation]);

  const signOut = async () => {
    setLogoutError('');
    setSigningOut(true);
    const sessionKey = getGetCurrentSessionQueryKey();
    await client.cancelQueries({
      predicate: (query) => query.queryKey[0] !== sessionKey[0],
    });
    client.removeQueries({
      predicate: (query) => query.queryKey[0] !== sessionKey[0],
    });
    if (!csrfToken) {
      setLogoutError('A session security token is unavailable. Reload the page before signing out.');
      setSigningOut(false);
      return;
    }
    try {
      await logout.mutateAsync();
      client.clear();
      const sessionKey = getGetCurrentSessionQueryKey();
      client.setQueryData<SessionStatus>(sessionKey, { authenticated: false, csrfToken: null });
      setLocation('/');
    } catch {
      setLogoutError('Sign out could not be confirmed. Your session may still be active.');
    } finally {
      setSigningOut(false);
    }
  };

  if (session.isLoading) {
    return <main className="dashboard-loading"><Brand /><div className="loading-card"><LoadingBlock lines={3} /><p className="eyebrow">Verifying owner session</p></div></main>;
  }
  if (session.isError) {
    return (
      <main className="dashboard-loading"><Brand />
        <div className="standalone-notice">
          <QueryNotice title="Session status unavailable" detail="Access cannot be confirmed, so no workspace data is shown." onRetry={() => void session.refetch()} testId="session" />
          <Link href="/sign-in" className="button-secondary" data-testid="link-go-sign-in">Go to sign in</Link>
        </div>
      </main>
    );
  }
  if (!session.data?.authenticated) return null;
  if (signingOut) {
    return (
      <main className="dashboard-loading">
        <Brand />
        <div className="loading-card"><LoadingBlock lines={3} /><p className="eyebrow">Closing owner session</p></div>
      </main>
    );
  }

  return (
    <div className="dashboard">
      <a href="#workspace-content" className="skip-link" data-testid="link-skip-content">Skip to content</a>
      <aside className="dash-sidebar">
        <Brand inverse />
        <WorkspaceNav variant="sidebar" />
        <div className="sidebar-lower">
          <div className="sidebar-privacy"><ShieldCheck size={17} aria-hidden="true" /><span>Owner only<br /><small>No live trading</small></span></div>
          <button type="button" className="sidebar-logout" onClick={signOut} disabled={logout.isPending} data-testid="button-logout"><LogOut size={17} aria-hidden="true" />{logout.isPending ? 'Signing out' : 'Sign out'}</button>
        </div>
      </aside>
      <div className="dash-main">
        <div className="dash-sticky">
          <header className="dash-topbar">
            <Brand />
            <button type="button" className="top-logout" onClick={signOut} disabled={logout.isPending} data-testid="button-logout-mobile"><LogOut size={16} aria-hidden="true" />{logout.isPending ? 'Signing out' : 'Sign out'}</button>
          </header>
          <ModeBar />
        </div>
        <main id="workspace-content" tabIndex={-1} className="dash-content page-enter">
          {logoutError && <div className="notice-gap"><QueryNotice title="Sign out issue" detail={logoutError} testId="logout" /></div>}
          {children}
        </main>
      </div>
      <WorkspaceNav variant="mobile" />
    </div>
  );
}
