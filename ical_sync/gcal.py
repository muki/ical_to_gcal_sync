"""Google Calendar API access: authenticated service, paginated listings."""

from __future__ import print_function

__all__ = ["auth_with_calendar_api", "get_gcal_events", "get_gcal_calendar"]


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

            logger.info("Starting interactive auth flow")
            flow = InstalledAppFlow.from_client_secrets_file(
                config["CLIENT_SECRET_FILE"], [config["SCOPES"]]
            )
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