# Runbook: scrub Social Security numbers from saved cases

**What it does.** `waive db scrub-ssn` opens every saved case and drops each value shaped like a Social Security number: `123-45-6789`, `123 45 6789`, or nine digits in a row. It uses the same rule that new cases have been saved under since PR #16. It re-saves only the cases it changed and prints counts only: cases read, cases changed, values dropped. It never prints a value. It makes no model call and costs nothing.

**When.** Run it once, after the release image with PR #16 is running on the VM. Cases saved before that release may hold such a value, for example an account number the vision model copied from a bill. Waive already hides those values when it shows or prints a case, but they stay in the encrypted blob until this scrub runs.

**Who.** The owner, or someone the owner names. It touches production data, so it is never run by an agent.

## Steps

Every command runs on the VM in `/opt/waive`, where the Compose stack lives.

1. **Connect.**

   ```sh
   ssh ubuntu@213.239.170.142
   cd /opt/waive
   ```

2. **Check the image has the command.** It should print the help text.

   ```sh
   docker compose exec app waive db scrub-ssn --help
   ```

   If it says `No such command 'scrub-ssn'`, the release with PR #16 is not running yet. Stop here.

3. **Back up the database**, as before earlier data changes:

   ```sh
   docker compose exec -T db pg_dump -U waive -Fc waive > /home/ubuntu/waive-before-ssn-scrub-$(date -u +%F).dump
   ls -l /home/ubuntu/waive-before-ssn-scrub-*.dump
   ```

   The file must not be empty.

4. **Dry run.** This writes nothing. Note the three numbers.

   ```sh
   docker compose exec app waive db scrub-ssn --dry-run
   ```

   It prints `Read N case(s). Would drop V value(s) shaped like an SSN from C case(s).` If V is 0, there is nothing to scrub: go to step 6.

5. **Scrub.**

   ```sh
   docker compose exec app waive db scrub-ssn
   ```

   It prints `Read N case(s). Dropped V value(s) shaped like an SSN from C case(s).` The numbers match the dry run, unless cases were added or deleted in between.

   If it prints `A case could not be opened (wrong WAIVE_VAULT_KEY?). Nothing was written.` and exits 2, nothing was written: the whole pass is one transaction and rolls back. Check that `WAIVE_VAULT_KEY` in `/opt/waive/.env` is the key the app runs with, and do not go on.

6. **Verify.**

   ```sh
   docker compose exec app waive db scrub-ssn --verify; echo "exit $?"
   ```

   Expect `... 0 value(s) shaped like an SSN left in 0 case(s).` and `exit 0`. Exit 1 means values remain: run step 5 again, then verify again.

7. **Check the app.**

   ```sh
   curl -s -o /dev/null -w "%{http_code}\n" https://waive.kindred-ai.dev/healthz
   ```

   Expect `200`. Then open one existing case's check page.

8. **Record** the date and the three counts in `docs/PROGRESS.md`. Counts only, never a value.

## Rollback

Restore the backup from step 3 only if the scrub broke cases (a check page fails to open, for example). A restore brings the dropped values back.

```sh
docker compose stop app
docker compose exec -T db pg_restore -U waive -d waive --clean --if-exists < /home/ubuntu/waive-before-ssn-scrub-YYYY-MM-DD.dump
docker compose start app
```

## Afterwards: backups still hold the old values

The scrub changes the live database only. The step 3 dump and every earlier dump still hold the old encrypted blobs. These include `/home/ubuntu/waive-before-*.dump` on the VM and the `var/*.db` copies on the build Mac.

Once step 7 passes, delete the step 3 dump. Deleting or keeping the older backups is the owner's decision, so it is not part of this runbook.

## What it does not touch

The command reads the sealed case blobs only. The following are **not scrubbed and not checked by `--verify`**. An exit code of 0 says nothing about them:

- **Scout requests:** a `scout_request` item keeps the hospital name as printed on a bill, saved before PR #16 without the SSN rule.
- **Contributions and evidence:** public-document text that passed the personal-information check before PR #16. That check caught `123-45-6789` and nine digits in a row, but not `123 45 6789`.
- **Clear columns:** each case's `prediction` and `outcome` columns. They hold tiers, bands, decisions and dates, no free text.
- **Logs:** request paths carry capability links only, and Uvicorn's access log is off.
