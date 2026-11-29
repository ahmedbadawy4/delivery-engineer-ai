"""Stand-ins for Slack, Jira and GitLab, used by the tests and the demo.

They follow the documented request and response shapes of the three APIs, check
what the agent sends the way the real services do (authentication, required
fields, file-exists rules), and send the same webhooks. They are not the real
services: see the README for what that means for what is proven.
"""
