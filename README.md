# feeds

RSS feeds for websites that don't publish one. A GitHub Action checks each
site daily and commits updated feeds to `docs/`, which GitHub Pages serves.

Feeds: `https://<user>.github.io/feeds/` (index of all feeds)

## Adding a site

Add a block to `sites.yaml` — usually just `slug`, `title`, `url` and a
`link_pattern` regex matching the post links on the page. Pushing the change
triggers a build. If entries come out wrong, add the optional CSS selectors
described at the top of `sites.yaml`.

Run locally: `pip install -r requirements.txt && python scrape.py [slug]`

A failed scrape leaves that feed untouched and marks the Action run as failed,
so GitHub emails you.
