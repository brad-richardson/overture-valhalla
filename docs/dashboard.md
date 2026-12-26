# Regional routing checks

[Open the dashboard](https://brad-richardson.github.io/overture-valhalla/) ·
[Browse the reports on GitHub](https://github.com/brad-richardson/overture-valhalla/tree/routing-reports) ·
[Workflow runs and downloads](https://github.com/brad-richardson/overture-valhalla/actions/workflows/release-check.yml)

The [workflow](../.github/workflows/release-check.yml) uses a standard GitHub-hosted Linux
runner to build both of the newest Overture releases with the same software. Each of the
[six areas](../checks/regions.toml) contributes 200 car, 60 truck, 70 bicycle and 70 walking
trips. Boston, London, Nairobi, São Paulo and Zurich cover urban networks with both driving
sides. Luxembourg adds longer intercity trips. These are fixed samples. They don't test
worldwide connectivity or a driver's ability to cross between extracts.

Choose a release and travel mode to see where trips changed. A lost route was possible only
on the earlier release. The [comparison rules](findings.md#release-check) flag an area and
mode for review if more than 2% of its trips break or more than 5% get substantially slower.
An intentional road change can trigger a review. The [known-answer cases](cases.md) check
specific rules on the newer data, including turns, truck access and timed restrictions.
A missing segment can make a case stale. Check the case before concluding a rule broke.

## Run or recover a check

The check runs on the 27th of each month and on changes to the dashboard or release checks.
In **Actions → Release check → Run workflow**, select `main` and leave both releases empty
to refresh the dashboard. Pull requests and runs with explicit releases produce a preview
only. Download the `report` artifact and open `dashboard/index.html` offline. The full
comparison in `report.json` includes individual trips and build metadata.

To reproduce a comparison from a [checkout](../README.md#try-it), choose two available
releases and use the newer one for the cases. For example,

```bash
uv run python checks/release.py 2026-11-18.0 2026-12-16.0
uv run python checks/expected.py 2026-12-16.0
uv run python checks/dashboard.py
```

Open `build/check/dashboard/index.html`. Both checks can return a nonzero status and still
write complete reports. The workflow publishes those results so regressions remain visible.
If either report is missing, the previous dashboard stays online.

## Hosting

The workflow keeps compact summaries on the `routing-reports` branch. Repeating a release
pair replaces its entry. Git retains the earlier revision. Only the dashboard, summaries
and a Markdown overview go on that branch. No routing tiles or hosted API are needed.

Choose **Settings → Pages → Source → GitHub Actions** once to host the site. The workflow
uses GitHub's own token. With Pages off, the reports are still available on GitHub.
If the newest checked release is over 45 days old the site shows a warning. GitHub can
[disable schedules after 60 days of repository inactivity](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).
Re-enable the workflow in Actions and run it manually to catch up.
