# Roadmap

It is in [docs/roadmap.md](docs/roadmap.md), with examples of what works and sketches of what is planned.

## Decisions made on the way

- **Timer and row at the same time:** the row comes first, so a timer for time t runs when everything up to t has been seen.
- **State** is plain data, declared with starting values. Anything that others should see belongs in a dataset.
- **A checkpoint** covers the whole program, between two events. Relations aren't in it, because they follow from the rows.
- **Services keep nothing.** After a restart they compare what they were told with the world outside.
- **Parameters** have one value for everyone. A value for each client would multiply the live queries.
- **Dataset definitions** live in packages, found through an entry point. There is no central registry.
