"use client";

export default function ErrorPage({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <main role="alert" className="mx-auto max-w-lg p-8">
      <h1 className="text-lg font-semibold">This screen stopped working</h1>
      <p className="mt-3 text-sm">
        The page could not be drawn. This says nothing about trading: orders, stops and the scanner run on the server.
        Check the broker app if you have an open position.
      </p>
      <p className="mt-2 break-words font-mono text-xs opacity-70">{error.message}</p>
      <button type="button" className="secondary-button mt-4" onClick={reset}>
        Try again
      </button>
    </main>
  );
}
