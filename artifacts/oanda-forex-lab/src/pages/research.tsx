import { FlaskConical } from 'lucide-react';
import { WorkspaceShell } from '@/components/workspace-shell';
import { PageHeading, UnavailablePanel } from '@/components/workspace-ui';

const QUESTIONS = [
  { title: 'Was the test period kept separate?', detail: 'A rule judged on the same history used to choose it has not been tested.' },
  { title: 'Are spread, slippage and financing included?', detail: 'Small average moves can disappear once realistic costs are applied.' },
  { title: 'Could the rule have known this at the time?', detail: 'Check that every input existed before the decision it informed.' },
  { title: 'How many variations were tried?', detail: 'The best of many attempts often looks better than it is. Record the attempts that failed.' },
  { title: 'Is the sample large enough to say anything?', detail: 'Inconclusive is a valid finding. Keep it alongside the others.' },
];

export default function Research() {
  return (
    <WorkspaceShell title="Research">
      <PageHeading title="Research">Historical study, kept apart from Practice activity.</PageHeading>
      <UnavailablePanel icon={<FlaskConical size={20} />} title="Backtest runs" testId="backtest-runs">
        Backtests cannot be started or listed from this workspace yet, so there are no results to show. Runs made elsewhere will not appear here.
      </UnavailablePanel>
      <section className="review-guide" aria-labelledby="review-title">
        <div>
          <h2 id="review-title">Questions to ask of any result</h2>
          <p>A historical result describes the past under its assumptions. It does not predict what comes next.</p>
        </div>
        <ul>
          {QUESTIONS.map((question) => <li key={question.title}><h3>{question.title}</h3><p>{question.detail}</p></li>)}
        </ul>
      </section>
    </WorkspaceShell>
  );
}
