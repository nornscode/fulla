# Your location

pls can know where you are. Your phone sends its location to pls with the free [OwnTracks](https://owntracks.org) app, and pls checks it when the answer depends on where you are: what's nearby, how long it takes to get somewhere, the weather, or "am I home yet". Only pls itself reads it. Friends and groups never can.

## Set it up

1. Make a token, keep a copy of it, and give it to pls. Fly can't show a secret again once it's set, so save the printed token before you close the terminal:

   ```bash
   TOKEN=$(openssl rand -hex 24); echo "$TOKEN"
   fly secrets set -a fulla FULLA_LOCATION_TOKEN="$TOKEN"
   ```

   Without this secret, the `/location` route does not exist. To check the token before touching the phone, send a status message, which pls accepts and ignores. A 200 means the token is right, and a 401 means it isn't:

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' -u "phone:$TOKEN" -H 'Content-Type: application/json' \
     -d '{"_type":"status"}' https://<your fulla app>.fly.dev/location
   ```

2. Install OwnTracks on your phone (iOS or Android) and open its settings:
   - **Mode:** HTTP
   - **URL:** `https://<your fulla app>.fly.dev/location`
   - **Authentication:** on. Put anything as the user ID and the token as the password.
3. Choose **Significant** monitoring. It reports when you've moved about 500 m, which is light on battery. **Move** mode reports more often and uses more battery.
4. Optionally, add regions such as Home and Work in OwnTracks. pls then hears when you arrive and leave, and knows which region you're in.

To check that it works, ask pls "where am I?". If OwnTracks shows Status Code 401, pls's log says why: "no Authorization header" means Authentication is off in OwnTracks, and a character count that differs from the expected one means the password has something extra or is missing a part.

You can also share a location with pls in Telegram, including live location. That works without OwnTracks.

## When you travel

pls follows your clock. When your phone reports from a new time zone, pls:

- answers in the new zone's time ("now", reminders, your calendar, the brief), and
- moves your timers with you, so a 7:30 brief comes at 7:30 wherever you are. Back home, they move back.

A timer you tied to one zone stays there. Say "every Friday at 4pm Pacific, remind me about the team call" and it keeps Pacific time while you travel. Say the time again without a zone to make it follow you.

You can also have pls act when something happens instead of at a time. "When I land somewhere new, tell me what's on tomorrow" starts pls the moment your phone crosses into a new zone. "When I get to the gym, ask me what I'm training" uses an OwnTracks region or a place you named.

pls works out the zone from the nearest major city in the time zone database, without sending your location anywhere. Close to a zone border, far from any city, it can guess the neighbouring zone. Moves between zones that keep the same clock (Toronto and New York) change nothing.

To keep everything on home time instead, set `FULLA_FOLLOW_ZONE=0`. Home is `FULLA_TIMEZONE`.

This needs a Norns that has time zones and events on its triggers. With an older Norns, your clock still follows you, but timers stay where they are and event timers aren't available.

Timers made before this are fixed in UTC. pls's timer list marks them, and they also drift an hour at a clock change. Ask pls to set each one again (for example, "set my brief to 7:30 on weekdays") to make it follow you.

## What pls keeps

pls keeps your latest location, your last 20 arrivals and departures, the places you've named, and the time zone you're in. It keeps no track history. When you change zones or cross a region, pls tells Norns only the zone or the place's name, never your coordinates. The data is in `location.json` on pls's volume.

- "Remember this spot as the gym" names where you are now, so later answers can say "at the gym".
- "Forget my location" deletes the latest location and the arrivals and departures. Named places stay until you drop them.
- To stop sending, turn off OwnTracks or remove `FULLA_LOCATION_TOKEN`.

pls can't ask your phone for a new location. It only knows what the phone last sent, and it tells you how old that is.
