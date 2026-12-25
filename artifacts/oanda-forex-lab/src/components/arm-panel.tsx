import { useEffect, useState } from 'react';
import type { UseFormReturn } from 'react-hook-form';
import { CircleHelp, CircleX, CircleCheck, LockKeyhole } from 'lucide-react';
import { Form, FormControl, FormDescription, FormField, FormItem, FormLabel, FormMessage } from '@/components/ui/form';
import { Input } from '@/components/ui/input';

export const ARM_PHRASE = 'ARM PRACTICE';

export interface ArmFormValues {
  confirmation: string;
}

export interface ArmCondition {
  id: string;
  label: string;
  /** null means the server has not confirmed it, which blocks arming. */
  met: boolean | null;
}

function ReconciliationAge({ lastReconciledAt }: { lastReconciledAt: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const time = lastReconciledAt ? new Date(lastReconciledAt).getTime() : Number.NaN;
  if (Number.isNaN(time)) return <>No reconciliation time reported.</>;
  const seconds = Math.max(0, Math.floor((now - time) / 1000));
  const age = seconds < 60 ? `${seconds} seconds` : seconds < 3600 ? `${Math.floor(seconds / 60)} min` : 'over an hour';
  return <>Last reconciliation: <span data-testid="text-reconciliation-age">{age} ago</span>, by this device&apos;s clock.</>;
}

export function ArmPanel({ conditions, submissionEnabled, armed, lastReconciledAt, form, busy, pending, onArm }: {
  conditions: ArmCondition[];
  submissionEnabled: boolean | null;
  armed: boolean;
  lastReconciledAt: string | null;
  form: UseFormReturn<ArmFormValues>;
  busy: boolean;
  pending: boolean;
  onArm: () => void;
}) {
  const allMet = conditions.every((condition) => condition.met === true);
  const phraseMatches = form.watch('confirmation') === ARM_PHRASE;

  if (armed && submissionEnabled === true) {
    return <p className="action-note" data-testid="status-arm-armed">The engine is already armed for Practice. Pause it to stop new submissions.</p>;
  }

  return (
    <>
      <ul className="condition-list" aria-label="Conditions for arming">
        {conditions.map(({ id, label, met }) => {
          const Icon = met === true ? CircleCheck : met === false ? CircleX : CircleHelp;
          return (
            <li key={id} className={met === true ? 'is-met' : 'is-unmet'} data-testid={`status-condition-${id}`}>
              <Icon size={17} aria-hidden="true" /><span>{label}</span><b>{met === true ? 'Met' : met === false ? 'Not met' : 'Unconfirmed'}</b>
            </li>
          );
        })}
      </ul>
      {submissionEnabled !== true ? (
        <div className="hard-block" data-testid="status-arm-blocked">
          <LockKeyhole size={18} aria-hidden="true" />
          <p>{submissionEnabled === false
            ? 'Arming is blocked in this workspace. Practice order submission is never enabled or initiated here.'
            : 'Arming is blocked until the server confirms its order submission setting.'}</p>
        </div>
      ) : (
        <Form {...form}>
          <form className="arm-form" onSubmit={form.handleSubmit(() => { if (allMet && !busy) onArm(); })} noValidate>
            <FormField
              control={form.control}
              name="confirmation"
              rules={{ validate: (value) => value === ARM_PHRASE || `Type ${ARM_PHRASE} exactly.` }}
              render={({ field }) => (
                <FormItem>
                  <FormLabel>Type {ARM_PHRASE} to confirm</FormLabel>
                  <FormControl><Input {...field} className="arm-input" autoComplete="off" autoCapitalize="characters" autoCorrect="off" spellCheck={false} disabled={pending} data-testid="input-arm-confirmation" /></FormControl>
                  <FormDescription>The server only accepts a reconciliation from the last 15 seconds. Type the phrase first, reconcile, then arm. <ReconciliationAge lastReconciledAt={lastReconciledAt} /></FormDescription>
                  <FormMessage />
                </FormItem>
              )}
            />
            <button type="submit" className="button-practice" disabled={!allMet || !phraseMatches || busy} data-testid="button-arm">{pending ? 'Arming Practice' : 'Arm Practice'}</button>
          </form>
        </Form>
      )}
    </>
  );
}
