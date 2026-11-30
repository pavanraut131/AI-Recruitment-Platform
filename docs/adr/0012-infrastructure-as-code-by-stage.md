# 0012 · Infrastructure as code, by stage: cloud-init and a bootstrap script for the VM now; Terraform when the infrastructure grows
**Status:** proposed (E5-00; **revised 2026-11-30 for free hosting first**: the first version chose Terraform for everything, which now applies from stage 3)  ·  **Date:** 2026-11-30

## Context
[ADR 0011](0011-hosting-on-one-vm-with-compose.md) moves stages 1 and 2 to one host running Docker Compose: the laptop, then one Oracle Cloud Always Free VM. The first version of this ADR chose Terraform with remote state and Workload Identity Federation, for about a hundred Google Cloud resources across three projects. The question now: **is Terraform worth it for one VM?**

What stage 2 actually consists of:
- **In Oracle:** one VCN made by the console wizard, one security list (80 and 443), one reserved public IP, one A1 instance with a boot volume, and a boot-volume backup policy.
- **Outside Oracle:** DNS records (DuckDNS or Cloudflare) and an R2 bucket.
- **Most of the configuration lives inside the VM:** packages, firewall, users, Docker, Tailscale, systemd timers, the Compose stack.

The forces:
- **Rebuildability matters more than ever.** A free VM can be reclaimed or lost with its account, so rebuilding it has to be scripted and rehearsed.
- **Creating an A1 instance often fails with "out of host capacity".** It is retried by hand, or in another availability domain, sometimes over hours or days.
- **Terraform for OCI needs an API signing key:** a long-lived private key on the owner's laptop. It also needs state to store and protect, for about five resources.
- **The owner is learning.** Time is better spent on the Linux layer now, and on Terraform where it pays off (stage 3).

## Decision
- **Stages 1–2: no Terraform.** The repeatable parts live in this repository:
  - **`infra/vm/cloud-init.yaml`:** pasted as user data when the VM is created. It creates the `hireflow` user and the SSH key, installs the basics, and runs the bootstrap.
  - **`infra/vm/bootstrap.sh`:** idempotent, safe to run any number of times. It sets up:
    - Docker and the Compose plugin;
    - the firewall (80 and 443 only, consistent with Docker);
    - unattended upgrades and fail2ban;
    - Tailscale SSH;
    - Docker log rotation and swap;
    - the deploy and backup timers.
  - **`infra/vm/README.md` and `infra/vm/oracle.md`:** the console steps, in order, with the values to pick (shape, image, boot volume, security list, reserved IP), plus what to do on a capacity error.
  - **The Compose stack and its scripts** from R1 (`docker-compose.release.yml`, the secret generator).
  - **A rebuild drill** (spec E5-11) proves that the scripts plus a backup recreate the environment.
- **The OCI Terraform provider is optional and not built now.** If the owner later wants the Oracle resources in code, a small `infra/oci/` root module (VCN, security list, reserved IP, instance with the same cloud-init) is the way, with its state in Object Storage. The VM's contents stay in cloud-init and the bootstrap either way.
- **Stage 2b (a paid VM)** uses the same cloud-init and bootstrap. Its provider's Terraform or CLI is optional.
- **Stage 3 (managed Google Cloud) uses Terraform,** as in the first version of this ADR:
  - small modules of our own;
  - `envs/staging` and `envs/production` in separate projects;
  - state in a locked-down GCS bucket;
  - secret values never in state;
  - Terraform owns the configuration and the pipeline owns the images;
  - CI authenticates with Workload Identity Federation, with no service-account keys.

  See the spec's Appendix A.
- **CI never holds credentials to the hosts.** In stages 1–2, GitHub only pushes images to GHCR, and the VM pulls them.

## Alternatives considered
- **Terraform for OCI now.** The upside: the network and instance are reviewed and diffable. Rejected for now:
  - it adds an API signing key and a state file for a handful of resources;
  - it doesn't help with capacity errors, which need manual retries;
  - it doesn't touch the VM's contents, which hold most of the configuration.
- **Ansible for the VM's contents.** A good tool for fleets. For one host, an idempotent shell script is shorter, needs nothing installed on the laptop, and is easier to read while learning.
- **NixOS or an immutable OS image.** Strong reproducibility, but a steep learning curve, and it would make the VM differ from the paid VMs of stage 2b.
- **Doing it all by hand, with notes.** Fast once, but the reclamation and account risks make an unscripted rebuild the likeliest failure.
- **Pulumi or OpenTofu for stage 3.** Unchanged from the first version: Terraform is chosen for documentation and examples on GCP; OpenTofu remains a drop-in option.

## Consequences
- **Easier:**
  - Stage 2 starts without an infrastructure-as-code toolchain or a cloud API key.
  - The bootstrap script is portable to any Ubuntu VM: Oracle now, Hetzner or another provider for stage 2b.
  - Rebuilds are rehearsed.
- **Harder:**
  - The few Oracle resources are created in the console, so drift there isn't visible in a plan.
  - The console steps must be kept current in `infra/vm/oracle.md`.
  - Two styles will exist later: scripts for VMs, Terraform for stage 3.
- **To watch:**
  - the bootstrap must stay idempotent (the PR that changes it runs it twice);
  - the console steps must still match Oracle's UI at rebuild time;
  - when stage 3 starts, this ADR's Terraform part becomes active and the stage 3 tickets apply.
