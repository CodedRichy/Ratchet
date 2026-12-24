# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Use GitHub's private reporting instead: open the repository's **Security** tab and choose **Report a vulnerability**. If that is unavailable, email wylin@duck.com.

You should get a reply within 7 days. Ratchet is maintained by one person, so a fix may take longer than that, and you will be told where it stands.

## What counts

- Code execution, path traversal or file writes outside the memory store, triggered by a fetched page
- A way to make Ratchet ignore a site's robots.txt
- Secrets or credentials written to the memory store or to logs

## Supported versions

Only the latest release gets fixes. Ratchet is alpha software.
