# RC01 static boot validation

CI checks the frozen identity-preserving MIBIB against the layout, including
both copies, their CRCs and the preserved identity records. Run the same
check from the repository root with

```sh
python3 -B scripts/verify-rc01-boot-materials.py --mibib-only
```

The report records `boot_materials_scope=mibib-only` and
`bootloader_validation=not-performed`. The `expected_bootloader_sha256`
field comes from `materials.json`. CI receives no U-Boot binary.

To also verify a local U-Boot file, set `candidate` to its path and run

```sh
python3 -B scripts/verify-rc01-boot-materials.py --uboot "$candidate"
```

The verifier checks the file size, digest, ELF and embedded board DTB.
It rejects symlinks and special files. Tests use a synthetic ELF and DTB.
The candidate's additional changes have yet to be mapped to corresponding
source, so the binary stays outside Git and published artifacts.

The verifier never executes the bootloader or writes NAND. The 64 KiB ENV
size comes from a static review. ENV import and save need separate testing.
The 256 KiB MIBIB container covers only part of the 1 MiB partition. Placement,
old copies, NAND boundaries, ECC, selection and power-loss recovery require
separate validation. No device identity data or
automatic flashing script is included.
