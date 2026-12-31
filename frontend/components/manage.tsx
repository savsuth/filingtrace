"use client";
// The forms of a person's own copy.
import { useRouter } from "next/navigation";
import { useActionState, useEffect, useState } from "react";

import { type Outcome, addCompany, removeCompany, setUp, signIn } from "@/app/companies/actions";
import { Button } from "@/components/ui/button";

const NONE: Outcome = { problem: null };
const FIELD =
  "h-10 w-full rounded-lg border border-input bg-card px-3 font-normal transition-colors hover:border-ring";

function Problem({ children }: { children: string | null }) {
  return (
    <p role="alert" className="text-sm text-destructive empty:hidden">
      {children}
    </p>
  );
}

function Field({ label, note, ...props }: { label: string; note?: string } & React.ComponentProps<"input">) {
  const id = `field-${props.name}`;
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <input id={id} className={FIELD} aria-describedby={note && `${id}-note`} {...props} />
      {note && (
        <p id={`${id}-note`} className="text-sm text-muted-foreground">
          {note}
        </p>
      )}
    </div>
  );
}

export function SignInForm() {
  const [outcome, action, pending] = useActionState(signIn, NONE);
  return (
    <form action={action} className="flex max-w-sm flex-col gap-4">
      <Field label="Password" name="password" type="password" autoComplete="current-password" required />
      <Problem>{outcome.problem}</Problem>
      <Button type="submit" disabled={pending} className="h-10 self-start px-5">
        {pending ? "Signing in" : "Sign in"}
      </Button>
    </form>
  );
}

export function SetupForm({ contactKnown }: { contactKnown: boolean }) {
  const [outcome, action, pending] = useActionState(setUp, NONE);
  return (
    <form action={action} className="flex max-w-lg flex-col gap-5">
      {!contactKnown && (
        <>
          <Field label="Name" name="name" autoComplete="name" maxLength={100} required />
          <Field
            label="Email address"
            name="email"
            type="email"
            autoComplete="email"
            maxLength={200}
            required
            note="The name and email address are stored with this copy and are sent only to SEC."
          />
        </>
      )}
      <label className="flex items-start gap-2.5">
        <input type="checkbox" name="agreed" value="yes" required className="mt-1 size-4 accent-primary" />
        <span>I agree that FilingTrace downloads filings from SEC on my behalf.</span>
      </label>
      <Problem>{outcome.problem}</Problem>
      <Button type="submit" disabled={pending} className="h-10 self-start px-5">
        {pending ? "Saving" : "Complete setup"}
      </Button>
    </form>
  );
}

export function AddCompanyForm() {
  const [outcome, action, pending] = useActionState(addCompany, NONE);
  return (
    <form action={action} className="flex flex-col gap-3">
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex w-48 flex-col gap-1.5 text-sm font-medium">
          Ticker or SEC number
          <input
            name="company"
            required
            maxLength={10}
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            placeholder="AMD"
            className={`${FIELD} uppercase placeholder:text-muted-foreground`}
          />
        </label>
        <label className="flex flex-col gap-1.5 text-sm font-medium">
          History
          <select name="years" defaultValue="3" className={FIELD}>
            {[1, 2, 3, 5, 10].map((years) => (
              <option key={years} value={years}>
                {years === 1 ? "1 year" : `${years} years`}
              </option>
            ))}
          </select>
        </label>
        <Button type="submit" disabled={pending} className="h-10 px-5">
          Add company
        </Button>
      </div>
      <Problem>{outcome.problem}</Problem>
    </form>
  );
}

export function RemoveCompany({ ticker, name }: { ticker: string; name: string }) {
  const [asking, setAsking] = useState(false);
  const [outcome, action, pending] = useActionState(removeCompany, NONE);
  if (!asking) {
    return (
      <Button variant="ghost" className="-my-1.5" aria-label={`Remove ${name}`} onClick={() => setAsking(true)}>
        Remove
      </Button>
    );
  }
  return (
    <form action={action} className="-my-1.5 flex items-center justify-end gap-1">
      <input type="hidden" name="ticker" value={ticker} />
      <Button type="submit" variant="destructive" disabled={pending} autoFocus aria-label={`Confirm removal of ${name}`}>
        Confirm
      </Button>
      <Button variant="ghost" onClick={() => setAsking(false)}>
        Cancel
      </Button>
      <Problem>{outcome.problem}</Problem>
    </form>
  );
}

/** Shows progress: loads the page's data again while something is under way. */
export function KeepCurrent({ every }: { every: number }) {
  const router = useRouter();
  useEffect(() => {
    const timer = setInterval(() => {
      if (!document.hidden) router.refresh();
    }, every);
    return () => clearInterval(timer);
  }, [router, every]);
  return null;
}
