# Update a link that already exists

“Let me set an optional expiration time on a link I already created. Existing links without an expiration must keep working. At or after the expiration time, return 410 Gone and do not count the redirect.”

Inspect the reviewed application's source, schema, public API and tests. Propose the update endpoint, migration, affected classes and tests. A nullable column storing a UTC instant is one option. Bring the schema change to the human design review before implementation.

Use the old executable to create two links in a disposable database and record their counts, including a nonzero count. Stop it, dump that PostgreSQL database, restore the dump into a fresh disposable database and run the new executable against the restored copy. Set an expiration on one existing code and leave the other as a control. With a controllable clock, exercise the expiring link immediately before and exactly at expiry, the control link, and both counts. Run the original tests as well. Retain evidence of the old and new counts, responses, and separate database recovery procedure.

On another disposable copy, force the upgrade to fail before it completes. Verify the recovery procedure by starting the old executable against the rolled-back or restored database and checking both original links and counts. Record which recovery path you tested.
