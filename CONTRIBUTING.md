# Contributing

Thank you for helping out. For larger changes, please open an issue first.

## Development

The tool is a single file, `hardware-audit.py`, and uses only the Python standard
library. Please keep it that way: it has to run on a bare live session. It
supports Python 3.9 and newer.

Run the tests with:

```bash
python3 -m unittest discover -s tests -v
```

The unit tests replace all system commands with fakes and never touch a real disk.

CI also checks the values found on its Linux, macOS, and Windows machines
(`tests/check_this_machine.py`), and erases a disk that exists only in memory and
checks that every byte is gone (`tests/wipe_virtual_disk.sh`, Linux only).

## Changes to disk erasing

- Checks must fail closed: if the state of a disk is unclear, refuse to erase it.
- Add a test for every condition under which a wipe is refused.
- Never test on a disk whose contents matter. Use `--wipe-dry-run`, or a virtual
  machine with a disposable disk.

## License of contributions

Contributions are accepted under the [Apache License 2.0](LICENSE), as described
in its section 5. Only submit work that you have the right to contribute.

## Reporting a problem

Include your operating system, Python version, the command you ran, and its
output. **Remove serial numbers** from reports and command output first.
