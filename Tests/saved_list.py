"""The app's saved list of issues, which hooks read in place of bd."""


def save(streams):
    """Save the list as a refresh of the app does, beside a store that has just changed."""
    noms = streams.ROOT / ".beads/embeddeddolt/mx/.dolt/noms"
    noms.mkdir(parents=True, exist_ok=True)
    (streams.ROOT / ".beads/metadata.json").write_text('{"dolt_mode": "embedded"}')
    (noms / "manifest").write_text("5:__DOLT__:one")
    change(streams)
    streams.beads.issues(streams, fresh=True)


def change(streams):
    """Change the store after the list was saved."""
    with open(streams.ROOT / ".beads/embeddeddolt/mx/.dolt/noms/journal", "a") as journal:
        journal.write("chunk")
