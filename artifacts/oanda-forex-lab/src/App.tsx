import { type FormEvent, type ReactNode, useEffect, useLayoutEffect, useState } from 'react';
import { MutationCache, QueryCache, QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query';
import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  CircleAlert,
  LockKeyhole,
  ShieldCheck,
  Signal,
  SlidersHorizontal,
  Unplug,
} from 'lucide-react';
import {
  getGetCurrentSessionQueryKey,
  getGetOwnerSetupStatusQueryKey,
  getHealthCheckQueryKey,
  getGetSystemStatusQueryKey,
  getReadinessCheckQueryKey,
  useGetCurrentSession,
  useGetOwnerSetupStatus,
  useGetSystemStatus,
  useHealthCheck,
  useLoginOwner,
  useSetupOwnerAccount,
  useReadinessCheck,
  type LoginInput,
  type OwnerSetupInput,
  type SessionStatus,
} from '@workspace/api-client-react';
import { Link, Route, Switch, useLocation, Router as WouterRouter } from 'wouter';
import { Brand, LoadingBlock, QueryNotice } from '@/components/workspace-ui';
import { ErrorBoundary } from '@/components/error-boundary';
import { Toaster } from '@/components/ui/toaster';
import { TooltipProvider } from '@/components/ui/tooltip';
import { SESSION_EXPIRED_EVENT } from '@/lib/session-events';
import ActivityPage from '@/pages/activity';
import Controls from '@/pages/controls';
import NotFound from '@/pages/not-found';
import Overview from '@/pages/overview';
import Research from '@/pages/research';
import './index.css';

function statusCode(error: unknown): number | null {
  if (typeof error === 'object' && error !== null && 'status' in error && typeof error.status === 'number') {
    return error.status;
  }
  return null;
}

function clearAuthenticatedDataOnUnauthorized(error: unknown) {
  if (statusCode(error) !== 401) return;
  queryClient.clear();
  queryClient.setQueryData<SessionStatus>(getGetCurrentSessionQueryKey(), {
    authenticated: false,
    csrfToken: null,
  });
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
  }
}

const queryClient = new QueryClient({
  queryCache: new QueryCache({ onError: clearAuthenticatedDataOnUnauthorized }),
  mutationCache: new MutationCache({ onError: clearAuthenticatedDataOnUnauthorized }),
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false },
  },
});

function SessionExpiryRedirector() {
  const [, setLocation] = useLocation();

  useLayoutEffect(() => {
    const handleExpiredSession = () => setLocation('/sign-in', { replace: true });
    window.addEventListener(SESSION_EXPIRED_EVENT, handleExpiredSession);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, handleExpiredSession);
  }, [setLocation]);

  return null;
}

function Home() {
  const health = useHealthCheck({ query: { queryKey: getHealthCheckQueryKey() } });
  const readiness = useReadinessCheck({ query: { queryKey: getReadinessCheckQueryKey() } });
  const system = useGetSystemStatus({ query: { queryKey: getGetSystemStatusQueryKey(), refetchOnWindowFocus: true } });
  // A failed refresh withholds the last known value instead of presenting it as current.
  const confirmedSystem = system.isError ? undefined : system.data;
  const submissionLabel = system.isLoading
    ? 'Checking'
    : confirmedSystem ? (confirmedSystem.brokerOrderSubmissionEnabled ? 'Enabled' : 'Disabled') : 'Unavailable';

  return (
    <main className="landing">
      <header className="public-nav">
        <Brand />
        <div className="nav-right">
          <span className="nav-note"><span className="tiny-led" /> Private research workspace</span>
          <Link href="/sign-in" className="nav-signin" data-testid="link-sign-in-nav">Owner sign in <ArrowRight size={15} /></Link>
        </div>
      </header>

      <section className="landing-hero page-enter">
        <div className="hero-copy">
          <p className="eyebrow"><span className="hero-kicker-dot" />PRIVATE FOREX RESEARCH</p>
          <h1>Observe first.<br /><em>Act never</em> by default.</h1>
          <p className="hero-intro">
            A private workspace for disciplined FX research, historical study and local paper simulation.
            No live execution. No assumed market data.
          </p>
          <div className="hero-actions">
            <Link href="/sign-in" className="button-primary" data-testid="link-owner-sign-in">Owner sign in <ArrowRight size={17} /></Link>
            <span className="hero-action-note"><LockKeyhole size={14} /> Invite-free, owner-operated</span>
          </div>
        </div>
        <div className="hero-illustration" aria-label="Diagram of research, study and guardrails within the workspace">
          <div className="diagram-topline"><span>WORKSPACE BOUNDARY</span><span className="mono">01 / 03</span></div>
          <div className="diagram-orbit orbit-outer" />
          <div className="diagram-orbit orbit-inner" />
          <div className="diagram-node node-core"><span className="node-glyph"><Activity size={25} /></span><strong>Research</strong><small>LOCAL FIRST</small></div>
          <div className="diagram-node node-left"><span className="node-glyph pale"><SlidersHorizontal size={17} /></span><strong>Study</strong></div>
          <div className="diagram-node node-right"><span className="node-glyph pale"><ShieldCheck size={17} /></span><strong>Guardrails</strong></div>
          <div className="diagram-node node-bottom"><span className="node-glyph muted-glyph"><Unplug size={17} /></span><strong>No live trading</strong></div>
          <div className="diagram-line line-a" /><div className="diagram-line line-b" /><div className="diagram-line line-c" />
          <div className="diagram-foot"><span>Order submission</span><span className="mono" data-testid="status-diagram-submission">{submissionLabel}</span></div>
        </div>
      </section>

      <section className="public-readout" aria-labelledby="readout-title">
        <div className="readout-heading">
          <div><p className="eyebrow">LIVE SERVER READOUT</p><h2 id="readout-title">The workspace, as it is.</h2></div>
          <p>These indicators come from the service. Unknown means unknown.</p>
        </div>
        <div className="readout-grid">
          <div className="readout-cell">
            <span className="readout-label"><Signal size={15} /> Server health</span>
            {health.isLoading ? <LoadingBlock lines={1} /> : health.isError ? <span className="readout-value value-unavailable">Unavailable</span> : <span className="readout-value">{health.data?.status ?? 'No status reported'}</span>}
            {health.isError && <button className="inline-retry" onClick={() => void health.refetch()} data-testid="button-retry-health">Retry health check</button>}
          </div>
          <div className="readout-cell">
            <span className="readout-label"><ShieldCheck size={15} /> Safe readiness</span>
            {readiness.isLoading ? <LoadingBlock lines={1} /> : readiness.isError ? <span className="readout-value value-unavailable">Unavailable</span> : <span className="readout-value">{readiness.data?.ready ? 'Ready' : readiness.data?.state === 'fault' ? 'Fault' : 'Paused'}</span>}
            {readiness.isError && <button className="inline-retry" onClick={() => void readiness.refetch()} data-testid="button-retry-readiness">Retry readiness check</button>}
          </div>
          <div className="readout-cell readout-callout">
            <span className="readout-label"><LockKeyhole size={15} /> Order submission</span>
            {system.isLoading ? <LoadingBlock lines={1} /> : <span className={`readout-value ${confirmedSystem ? '' : 'value-unavailable'}`} data-testid="status-public-submission">{submissionLabel}</span>}
            <span className="readout-sub">{system.isLoading ? 'Checking the server setting.' : confirmedSystem ? 'Server setting for OANDA Practice orders.' : 'The server setting could not be confirmed.'}</span>
            {!system.isLoading && !confirmedSystem && <button type="button" className="inline-retry" onClick={() => void system.refetch()} disabled={system.isFetching} data-testid="button-retry-public-submission">{system.isFetching ? 'Checking' : 'Retry status check'}</button>}
          </div>
        </div>
      </section>

      <section className="principles">
        <div className="principles-intro">
          <p className="eyebrow">A SMALL, EXPLICIT SCOPE</p>
          <h2>Research without<br />the theater.</h2>
          <p>Quiet tools for careful work. The workspace never fills in missing facts with convincing-looking numbers.</p>
        </div>
        <div className="principle-list">
          <article className="principle-row"><span className="principle-index">01</span><div><h3>Historical research</h3><p>Study ideas and preserve results, including the inconclusive ones.</p></div><ArrowUpRight size={18} /></article>
          <article className="principle-row"><span className="principle-index">02</span><div><h3>Local paper simulation</h3><p>Explore simulated workflows without representing them as broker activity.</p></div><ArrowUpRight size={18} /></article>
            <article className="principle-row"><span className="principle-index">03</span><div><h3>Practice, behind gates</h3><p>Practice access needs server credentials. Order submission has its own server setting.</p></div><ArrowUpRight size={18} /></article>
        </div>
      </section>
      <footer className="public-footer"><Brand /><span>Research infrastructure</span><span className="mono">PAUSED BY DEFAULT</span></footer>
    </main>
  );
}

function SignIn() {
  const [, setLocation] = useLocation();
  const queryClientInstance = useQueryClient();
  const session = useGetCurrentSession({ query: { queryKey: getGetCurrentSessionQueryKey() } });
  const setupStatus = useGetOwnerSetupStatus({
    query: { queryKey: getGetOwnerSetupStatusQueryKey() },
  });
  const login = useLoginOwner();
  const ownerSetup = useSetupOwnerAccount();
  const [password, setPassword] = useState('');
  const [setupToken, setSetupToken] = useState('');
  const [formError, setFormError] = useState('');
  const setupAvailable = setupStatus.data?.setupAvailable === true;
  const authPending = setupAvailable ? ownerSetup.isPending : login.isPending;

  useEffect(() => {
    if (session.data?.authenticated) setLocation('/dashboard', { replace: true });
  }, [session.data?.authenticated, setLocation]);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFormError('');
    try {
      const result = setupAvailable
        ? await ownerSetup.mutateAsync({
            data: { setupToken, password } satisfies OwnerSetupInput,
          })
        : await login.mutateAsync({ data: { password } satisfies LoginInput });
      if (result.authenticated) {
        await queryClientInstance.invalidateQueries({ queryKey: getGetCurrentSessionQueryKey() });
        await queryClientInstance.invalidateQueries({ queryKey: getGetOwnerSetupStatusQueryKey() });
        setLocation('/dashboard', { replace: true });
      } else {
        setFormError('The service did not establish an authenticated session.');
      }
    } catch {
      setFormError(
        setupAvailable
          ? 'Owner setup was not completed. Check the token and try again.'
          : 'Sign in was not completed. Check the details or try again.',
      );
    } finally {
      setPassword('');
      setSetupToken('');
      login.reset();
      ownerSetup.reset();
      queryClientInstance.getMutationCache().clear();
    }
  };

  return (
    <main className="auth-page page-enter">
      <header className="auth-nav"><Brand /><Link href="/" className="back-link" data-testid="link-back-home">Back to overview <ArrowRight size={15} /></Link></header>
      <div className="auth-layout">
        <section className="auth-aside">
          <p className="eyebrow">OWNER ACCESS</p>
          <h1 className="serif">A measured<br />space for<br /><em>research.</em></h1>
          <div className="access-note"><LockKeyhole size={17} /><p>Access is restricted to the workspace owner. Initial setup is one-time and requires a private token.</p></div>
          <div className="access-rule"><span />SESSION SECURITY<span /></div>
        </section>
        <section className="auth-panel">
          <div className="auth-panel-top"><span className="auth-icon"><LockKeyhole size={19} /></span><span className="eyebrow">SECURE SESSION</span></div>
          <h2>{setupAvailable ? 'Set up owner access' : 'Sign in'}</h2>
          <p className="auth-description">
            {setupAvailable
              ? 'Complete the one-time setup. The server generates and stores the password hash.'
              : 'Use your owner account to continue to the private workspace.'}
          </p>
          {session.isLoading && <div className="session-check" role="status"><span className="mini-spinner" /> Checking existing session…</div>}
          {setupStatus.isLoading && <div className="session-check" role="status"><span className="mini-spinner" /> Checking owner setup…</div>}
          {setupStatus.isError && <QueryNotice title="Setup status unavailable" detail="You may still attempt sign in. The server will determine access." onRetry={() => void setupStatus.refetch()} />}
          {session.isError && <QueryNotice title="Session check unavailable" detail="You may still attempt sign in. The server will determine access." onRetry={() => void session.refetch()} />}
          {(!setupStatus.isLoading || setupStatus.isError) && <form onSubmit={submit} className="signin-form">
            {setupAvailable && <>
              <label htmlFor="owner-setup-token">One-time setup token</label>
              <input id="owner-setup-token" type="password" autoComplete="off" required minLength={32} maxLength={1024} value={setupToken} onChange={(event) => setSetupToken(event.target.value)} data-testid="input-setup-token" />
            </>}
            <label htmlFor="owner-password">{setupAvailable ? 'New owner password' : 'Owner password'}</label>
            <input id="owner-password" type="password" autoComplete={setupAvailable ? 'new-password' : 'current-password'} required minLength={setupAvailable ? 12 : 1} maxLength={1024} value={password} onChange={(event) => setPassword(event.target.value)} data-testid="input-password" />
            {(formError || login.isError || ownerSetup.isError) && <p className="form-error" role="alert"><CircleAlert size={16} />{formError || (setupAvailable ? 'Owner setup was not completed. Please try again.' : 'Sign in was not completed. Please try again.')}</p>}
            <button type="submit" className="button-primary signin-submit" disabled={authPending} data-testid={setupAvailable ? 'button-submit-owner-setup' : 'button-submit-login'}>
              {authPending ? <><span className="mini-spinner light" /> {setupAvailable ? 'Setting up…' : 'Verifying…'}</> : <>{setupAvailable ? 'Create owner account' : 'Continue securely'} <ArrowRight size={17} /></>}
            </button>
          </form>}
          <div className="form-footnote"><ShieldCheck size={16} /><span>Credentials are sent to the authentication service and are not saved in this browser.</span></div>
          <div className="signin-divider"><span /><span className="mono">PRIVATE · OWNER ONLY</span><span /></div>
        </section>
      </div>
      <footer className="auth-footer"><span>OANDA Forex Lab</span><span>Research workspace · No live execution</span></footer>
    </main>
  );
}

function RoutedErrorBoundary({ children }: { children: ReactNode }) {
  const [location] = useLocation();
  return <ErrorBoundary resetKey={location}>{children}</ErrorBoundary>;
}

function Router() {
  return (
    <RoutedErrorBoundary>
      <Switch>
        <Route path="/" component={Home} />
        <Route path="/sign-in" component={SignIn} />
        <Route path="/dashboard" component={Overview} />
        <Route path="/research" component={Research} />
        <Route path="/activity" component={ActivityPage} />
        <Route path="/controls" component={Controls} />
        <Route component={NotFound} />
      </Switch>
    </RoutedErrorBoundary>
  );
}

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <WouterRouter base={import.meta.env.BASE_URL.replace(/\/$/, '')}>
          <SessionExpiryRedirector />
          <Router />
        </WouterRouter>
        <Toaster />
      </TooltipProvider>
    </QueryClientProvider>
  );
}

export default App;
