---
name: upgrade-openms-insight
description: Use when bumping openms-insight (the Vue-based Table, LinePlot, Heatmap, VolcanoPlot, SequenceView components) in one or more apps, or when an Insight upgrade broke a view.
---

# Upgrade openms-insight

openms-insight is a template dependency: the template's `requirements.txt` pins
it exactly (for example `openms-insight==0.7.12`), and every app takes that pin
through the template sync. An app does not pin it again in `requirements-app.txt`;
two different `==` pins of one package make pip fail. An upgrade is therefore one
template PR, followed by the template sync in each app, where the steps below are
checked again against the app's own views.

## Steps

1. **Read the changelog** between the pinned and the target version (GitHub
   releases of `t0mdavid-m/openms-insight`, or the PyPI history). Note renamed
   arguments, changed defaults, and changes to selection/cross-linking
   identifiers: those break silently, a view still renders but stops
   filtering the others.
2. **Find every use** in the app:
   ```bash
   grep -rn "openms_insight\|from openms_insight\|show_insight_table" --include='*.py' .
   ```
3. **Bump the pin** in the template's `requirements.txt` (exact `==` pin, not
   `>=`: an unpinned Insight upgrade has changed views under a running
   deployment before) and install it. A release needs a version published on
   PyPI.
4. **Adapt call sites** to renamed or removed arguments.
5. **Prove it renders and links.** AppTest cannot see Insight components, so
   tests passing proves nothing about the views. Start the app, open every
   results page that uses Insight with the demo workspace or example data, and
   check per view: it renders, pagination/zoom works, and selecting in one
   component updates the linked ones. `verify-webapp-usability` (`gate.py`)
   automates the render check. Compare against screenshots from the old
   version where the layout matters.
6. **Theme**: check both light and dark theme; Insight reads the theme from
   Streamlit's render args.
7. **PR** to the template, listing the views checked; then the template sync
   PR per app, listing that app's views checked.

## Several apps at once

Do the app with the most Insight views first (quantms-web), fix what breaks,
then the others. A fix needed in more than one app that belongs in a shared
helper (`src/common/insight_tables.py` style) goes through
`upstream-to-template` if the helper is template-owned.

## Checklist

- [ ] Changelog read; breaking changes listed
- [ ] Exact pin bumped
- [ ] Every Insight results page opened and cross-linking checked, light and dark
- [ ] One PR per app with the views checked
