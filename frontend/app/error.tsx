"use client";

export default function ErrorPage({ reset }: { reset: () => void }) {
  return (
    <div role="alert" className="flex flex-col items-start gap-4 pt-12">
      <h1 className="type-wide text-3xl font-bold">This page could not be loaded</h1>
      <p>The data service may be unavailable. Verify that the API and database are running, then reload the page.</p>
      <button
        type="button"
        onClick={reset}
        className="rounded-lg bg-primary px-4 py-2.5 font-medium text-primary-foreground transition-colors hover:bg-primary/90"
      >
        Try again
      </button>
    </div>
  );
}
