# Releasing the voice app on a server

The server starts the app from the files named in `COMPOSE_FILE` in
`/opt/dograh/.env`. **That list is the release.** A file passed with `-f` and not
added to the list is lost at the next plain `docker compose up`, and the old
version comes back.

1. Put every override file in `/opt/dograh/` (never `/root/` or `/tmp/`) and add
   it to `COMPOSE_FILE`.
2. Start it with plain `docker compose up -d --no-deps <service>`, without `-f`.
   Recreating `api` drops live AI calls: wait until none are up.
3. Finish with the check. The release is not done until it says `SAFE`:

   ```bash
   bash deploy/restart-safe.sh
   ```

`NOT SAFE` means a restart would change something; it names the service. `--fix`
adds the files the running app was started with to `COMPOSE_FILE`, proves that a
restart then changes nothing, and puts the old list back if it cannot. It
restarts nothing.

Never rebuild an image under a tag that is running: give each release its own.

Public sign-up is closed in the host's nginx (`location ^~ /api/v1/auth/signup`).
Keep that block in every site file that serves the app.

`deploy/restart-safe.selftest.sh` tests the check on throwaway containers.
