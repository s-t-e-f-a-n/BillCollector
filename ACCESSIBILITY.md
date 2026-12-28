# Accessibility

BillCollector's web UI is the primary way to operate the daemon (onboarding,
dashboard, tasks, recipes, live run view, downloads, settings). We aim for a
UI that is operable without a mouse and readable at adjustable contrast and
text sizes, and we take reports of accessibility barriers seriously.

## Supported environments

- Modern, current major browsers (Chrome/Chromium, Firefox, Edge, Safari).
  The UI is a standard responsive web app; no plugin or extension is needed.
- The **live run view** streams a real browser session over noVNC. It is
  interactive content (a remote desktop canvas), so it cannot be made fully
  accessible from the outside - it exists so that a human can step into a
  paused run. All run state (status, current step, result) is also shown as
  text on the run's UI page, so you can follow and manage runs without
  entering the VNC view.

## Known limitations

- The noVNC live session is a canvas and is not keyboard/screen-reader
  navigable.
- Some dialogs and the recipe editor are optimized for keyboard use but have
  not been fully audited against WCAG criteria.

## Reporting barriers

Please open an issue (bug report) or a Q&A discussion describing what you
are trying to do and where the UI gets in your way. Reports are triaged
like any other bug. If you need access help in the meantime, the Q&A
discussion category is the fastest route.
