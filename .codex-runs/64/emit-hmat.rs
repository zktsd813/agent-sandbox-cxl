// Export the Firecracker table for QEMU's -acpitable option.
use std::io::{self, Write};

use acpi_tables::{Hmat, Sdt};
use vm_memory::{Bytes, GuestAddress, GuestMemoryMmap};

fn main() -> io::Result<()> {
    let address = GuestAddress(0);
    let memory = GuestMemoryMmap::<()>::from_ranges(&[(address, 4096)]).unwrap();
    let mut hmat = Hmat::new(*b"FIRECK", *b"FCVMHMAT", 0);
    hmat.write_to_guest(&memory, address).unwrap();
    let mut data = vec![0; hmat.len()];
    memory.read_slice(&mut data, address).unwrap();
    io::stdout().write_all(&data)
}
