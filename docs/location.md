# Your location

Fulla can know where you are. Your phone sends its location to Fulla with the free [OwnTracks](https://owntracks.org) app, and Fulla checks it when the answer depends on where you are: what's nearby, how long it takes to get somewhere, the weather, or "am I home yet". Only Fulla itself reads it. Friends and groups never can.

## Set it up

1. Make a token and give it to Fulla:

   ```bash
   fly secrets set -a fulla FULLA_LOCATION_TOKEN=$(openssl rand -hex 24)
   ```

   Without this secret, the `/location` route does not exist.

2. Install OwnTracks on your phone (iOS or Android) and open its settings:
   - **Mode:** HTTP
   - **URL:** `https://<your fulla app>.fly.dev/location`
   - **Authentication:** on. Put anything as the user ID and the token as the password.
3. Choose **Significant** monitoring. It reports when you've moved about 500 m, which is light on battery. **Move** mode reports more often and uses more battery.
4. Optionally, add regions such as Home and Work in OwnTracks. Fulla then hears when you arrive and leave, and knows which region you're in.

To check that it works, ask Fulla "where am I?".

You can also share a location with Fulla in Telegram, including live location. That works without OwnTracks.

## What Fulla keeps

Fulla keeps your latest location, your last 20 arrivals and departures, and the places you've named. It keeps no track history. The data is in `location.json` on Fulla's volume.

- "Remember this spot as the gym" names where you are now, so later answers can say "at the gym".
- "Forget my location" deletes the latest location and the arrivals and departures. Named places stay until you drop them.
- To stop sending, turn off OwnTracks or remove `FULLA_LOCATION_TOKEN`.

Fulla can't ask your phone for a new location. It only knows what the phone last sent, and it tells you how old that is.
