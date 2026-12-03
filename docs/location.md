# Your location

Fulla can know where you are. Your phone sends its location to Fulla with the free [OwnTracks](https://owntracks.org) app, and Fulla checks it when the answer depends on where you are: what's nearby, how long it takes to get somewhere, the weather, or "am I home yet". Only Fulla itself reads it. Friends and groups never can.

## Set it up

1. Make a token, keep a copy of it, and give it to Fulla. Fly can't show a secret again once it's set, so save the printed token before you close the terminal:

   ```bash
   TOKEN=$(openssl rand -hex 24); echo "$TOKEN"
   fly secrets set -a fulla FULLA_LOCATION_TOKEN="$TOKEN"
   ```

   Without this secret, the `/location` route does not exist. To check the token before touching the phone, send a status message, which Fulla accepts and ignores. A 200 means the token is right, and a 401 means it isn't:

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' -u "phone:$TOKEN" -H 'Content-Type: application/json' \
     -d '{"_type":"status"}' https://<your fulla app>.fly.dev/location
   ```

2. Install OwnTracks on your phone (iOS or Android) and open its settings:
   - **Mode:** HTTP
   - **URL:** `https://<your fulla app>.fly.dev/location`
   - **Authentication:** on. Put anything as the user ID and the token as the password.
3. Choose **Significant** monitoring. It reports when you've moved about 500 m, which is light on battery. **Move** mode reports more often and uses more battery.
4. Optionally, add regions such as Home and Work in OwnTracks. Fulla then hears when you arrive and leave, and knows which region you're in.

To check that it works, ask Fulla "where am I?". If OwnTracks shows Status Code 401, Fulla's log says why: "no Authorization header" means Authentication is off in OwnTracks, and a character count that differs from the expected one means the password has something extra or is missing a part.

You can also share a location with Fulla in Telegram, including live location. That works without OwnTracks.

## What Fulla keeps

Fulla keeps your latest location, your last 20 arrivals and departures, and the places you've named. It keeps no track history. The data is in `location.json` on Fulla's volume.

- "Remember this spot as the gym" names where you are now, so later answers can say "at the gym".
- "Forget my location" deletes the latest location and the arrivals and departures. Named places stay until you drop them.
- To stop sending, turn off OwnTracks or remove `FULLA_LOCATION_TOKEN`.

Fulla can't ask your phone for a new location. It only knows what the phone last sent, and it tells you how old that is.
