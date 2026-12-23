"""Google Calendar API access: authenticated service, paginated listings."""

from __future__ import print_function

__all__ = ["auth_with_calendar_api", "get_gcal_events", "get_gcal_calendar"]


def _console_auth(flow):
    """Manual OAuth: print the auth URL, accept the pasted redirect URL.

    Works on any machine with a terminal - the user opens the URL on whatever
    device has a browser, and pastes back the full URL the redirect lands on
    (even if the page fails to load). The pasted URL must be complete and
    fresh (auth codes expire within minutes).
    """
    import sys
    from urllib.parse import parse_qs, urlparse

    # Desktop-type clients may use http://localhost (any port) without
    # console registration. The redirect lands on a page that fails to
    # load - that is expected; the user pastes the URL back. Setting
    # flow.redirect_uri covers both the auth request and the token
    # exchange (requests_oauthlib sends it from the session).
    flow.redirect_uri = "http://localhost"
    auth_url, state = flow.authorization_url(prompt="consent")
    print("Open this URL in a browser on ANY device to authorize:")
    print()
    print(auth_url)
    print()
    redirect_url = input(
        "After approving, paste the full redirect URL here "
        "(the browser address bar URL, even if the page failed to load): "
    ).strip()
    if not redirect_url:
        print("No URL entered, aborting.", file=sys.stderr)
        sys.exit(1)

    params = {k: v[0] for k, v in parse_qs(urlparse(redirect_url).query).items()}
    if "error" in params:
        print(
            "Google returned an error: %s (%s)"
            % (params["error"], params.get("error_description", "")),
            file=sys.stderr,
        )
        sys.exit(1)
    if params.get("state") != state:
        print(
            "State mismatch - the pasted URL is not from this run's auth "
            "request. Re-run and paste the URL from THIS run.",
            file=sys.stderr,
        )
        sys.exit(1)
    code = params.get("code")
    if not code:
        print(
            "No 'code' parameter in the pasted URL - copy the FULL address "
            "bar URL, including ?code=...&state=...",
            file=sys.stderr,
        )
        sys.exit(1)
    try:
        # Pass the code directly instead of authorization_response:
        # oauthlib's redirect-URI parser rejects non-https URLs and the
        # pasted URL is http://localhost (run_local_server works around
        # this by swapping the scheme). We validate state/error/code
        # ourselves above; the token POST itself goes to https and
        # carries redirect_uri + PKCE code_verifier from the session.
        flow.fetch_token(code=code)
    except Exception as e:
        print(
            "Token exchange failed (%s). Check the pasted URL is complete "
            "and unexpired, then re-run." % str(e),
            file=sys.stderr,
        )
        sys.exit(1)
    return flow.credentials


def auth_with_calendar_api(config, logger):
    """Build an authenticated Google Calendar API service.

    Fails fast (SystemExit 1) with a loud message when credentials cannot be
    refreshed non-interactively — never enters the interactive browser flow
    from an unattended run (AUDIT F1). The interactive flow only runs when a
    TTY is attached and ``REAUTH`` is set truthy in the config.
    """
    import os
    import sys

    from googleapiclient.discovery import build
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = None
    if os.path.exists(config["CREDENTIAL_PATH"]):
        try:
            logger.info("Loading cached credentials")
            creds = Credentials.from_authorized_user_file(
                config["CREDENTIAL_PATH"], [config["SCOPES"]]
            )
        except Exception as e:
            logger.warning(
                'Failed to load cached credentials, exception was "%s"' % str(e)
            )
            os.unlink(config["CREDENTIAL_PATH"])

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            logger.info("Refreshing credentials")
            try:
                creds.refresh(Request())
            except Exception as e:
                logger.error(
                    "Credential refresh failed (%s). Re-run the auth flow "
                    "interactively to obtain fresh tokens." % str(e)
                )
                sys.exit(1)
        else:
            interactive = sys.stdin.isatty() and config.get("REAUTH", False)
            if not interactive:
                logger.error(
                    "Credentials are missing or need manual approval and this "
                    "run is not interactive. Create %s by running the auth "
                    "flow on a machine with a browser (see DEPLOY.md), then "
                    "copy it here. Aborting." % config["CREDENTIAL_PATH"]
                )
                sys.exit(1)
            from google_auth_oauthlib.flow import InstalledAppFlow

            flow = InstalledAppFlow.from_client_secrets_file(
                config["CLIENT_SECRET_FILE"], [config["SCOPES"]]
            )
            if config.get("OAUTH_CONSOLE", True):
                # Manual flow (replaces the removed run_console/OOB flow):
                # print the auth URL, user opens it on ANY device, approves,
                # and pastes the resulting redirect URL back. No browser and
                # no local port needed on this machine.
                logger.info("Starting console auth flow")
                creds = _console_auth(flow)
            else:
                logger.info("Starting local-server auth flow")
                creds = flow.run_local_server(port=0)

        # save credentials if successful
        with open(config["CREDENTIAL_PATH"], "w") as token:
            token.write(creds.to_json())

    return build("calendar", "v3", credentials=creds)


def get_gcal_events(
    calendar_id,
    service,
    logger,
    from_time=None,
    to_time=None,
    show_deleted=False,
):
    """Retrieve events from a Google Calendar, handling pagination.

    ``to_time`` bounds the listing (F5): without it, ``singleEvents=True``
    expands recurring events arbitrarily far into the future.
    """
    logger.debug("Retrieving Google Calendar events")

    def _list(**kwargs):
        return (
            service.events()
            .list(calendarId=calendar_id, singleEvents=True, orderBy="startTime", **kwargs)
            .execute()
        )

    events_result = _list(
        timeMin=from_time,
        timeMax=to_time,
        showDeleted=show_deleted,
    )
    events = events_result.get("items", [])

    while "nextPageToken" in events_result:
        events_result = _list(
            timeMin=from_time,
            timeMax=to_time,
            showDeleted=show_deleted,
            pageToken=events_result["nextPageToken"],
        )
        new_events = events_result.get("items", [])
        events.extend(new_events)
        logger.debug(
            "> Found {:d} events on new page, {:d} total".format(
                len(new_events), len(events)
            )
        )

    logger.info(
        "> Found {:d} events in Google Calendar{}".format(
            len(events), " (multi page)" if len(events) else ""
        )
    )
    return events


def get_gcal_calendar(calendar_id, service):
    """Retrieve the calendar resource itself (e.g. for its timeZone)."""
    return service.calendars().get(calendarId=calendar_id).execute()