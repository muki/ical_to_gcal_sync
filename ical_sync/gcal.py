"""Google Calendar API access: authenticated service, paginated listings."""

from __future__ import print_function

__all__ = ["auth_with_calendar_api", "get_gcal_events", "get_gcal_calendar"]


def _console_auth(flow, logger):
    """Manual OAuth: print the auth URL, accept the pasted redirect URL.

    Works on any machine with a terminal - the user opens the URL on whatever
    device has a browser, and pastes back the full URL the redirect lands on
    (even if the page fails to load). PKCE (code_verifier) is validated by
    fetch_token; the redirect URL must be complete and fresh (codes expire
    in minutes).
    """
    import sys

    # Desktop-type clients may use http://localhost (any port) without
    # console registration. The redirect lands on a page that fails to
    # load - that is expected; the user pastes the URL back. Setting
    # flow.redirect_uri covers both the auth request and the token
    # exchange (requests_oauthlib sends it from the session).
    flow.redirect_uri = "http://localhost"
    auth_url, _state = flow.authorization_url(prompt="consent")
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
    try:
        flow.fetch_token(authorization_response=redirect_url)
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
                creds = _console_auth(flow, logger)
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