# Distribution implementation boundaries

Ubuntu-specific login integration lives in `provisioning/distributions/`; the
header remains in `provisioning/login.sh`. Supporting another distribution needs
its own state adapter and an explicit integration choice, not Ubuntu file-path
checks scattered through the header. This separation does **not** imply other
distributions are supported today.

Other existing Ubuntu-specific areas are the installer eligibility/prerequisite
checks and `lib/crow.sh` (APT packages and rootless-runtime preparation). Those
should move behind distribution boundaries when another distribution is added.
Linux certificate activation (`update-ca-certificates`), trust-store paths and
template trust cleanup are also Debian/Ubuntu conventions; separate those from
the shared certificate validation and Windows discovery logic. Container-image
package managers belong to each image, not to the WSL host adapter.
WSL integration settings, Windows certificate discovery and the instance/network
model are separate concerns and should not become Ubuntu adapters merely because
Ubuntu is the currently supported host.
