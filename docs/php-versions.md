# Per-site PHP versions

Each site selects its own PHP runtime, and sites on one server can run different PHP versions. The runtimes come from Barectl's pinned [runtime catalog](target-architecture.md#nix) ([ADR 0028](adr/0028-supply-runtimes-and-tools-from-pinned-nix.md)), not from APT, and each site runs its own PHP-FPM master for its selection ([ADR 0038](adr/0038-drain-site-php-through-private-haproxy.md)).

| Task | Where | Document |
| --- | --- | --- |
| Install PHP 8.4 or 8.5 on a server | **Server Settings → PHP versions → Add PHP version** | [Runtimes](runtimes.md) |
| Choose a new site's PHP | **Create site > PHP version** | [Creating a PHP site](sites.md#creating-a-site) |
| Move a site to another PHP runtime without dropped requests | The site's **Settings** | [Site PHP selection](runtimes.md#site-php-selection) |
| Set what the server's plain `php`, `composer` and `wp` run | **Server Settings → Default PHP and Default Node.js** | [Server command defaults](runtime-defaults.md) |
| Apply a newer catalog build without dropped requests | **Server Advanced → PHP versions → Update available** | [Catalog updates](#catalog-updates) |
| Let the server install newer builds of the same release line | **Server Settings → Automatic runtime and tool updates** | [Automatic updates](#automatic-updates) |
| Remove an unused PHP version | **Server Advanced → PHP versions → Remove runtime** | [Removing a runtime](#removing-a-runtime) |

The offered PHP runtimes are `php84` and `php85`, the default builds of PHP 8.4 and 8.5 at the catalog's pinned nixpkgs revision for the server's architecture. A runtime's exact build changes through a reviewed catalog update shipped with a Barectl release, or through [automatic updates](#automatic-updates) an Administrator turned on. Builds dropped from a later catalog stay recognized as retired, so a newer controller still identifies them on older servers.

A switch is refused when the target runtime lacks a PHP module the site's current runtime loads, naming the module. Changing a site's PHP changes its PHP-FPM master and its `bin/php`, `bin/composer` and `bin/wp` wrappers; it does not touch the site's files, other sites or the server defaults.

The catalog locks the packaged `redis` extension (phpredis 6.4.0) for each PHP runtime and a site can enable it for its own master ([PHP extensions](runtimes.md#php-extensions)); other extensions beyond each build's packaged set, such as imagick, are not offered. The [competitor and package-source analysis](php-versions-competitor-analysis.md) compares per-site PHP with hosted panels, native server panels and container platforms.

## Removing a runtime

**Server Advanced → PHP versions** offers **Remove runtime** for an installed PHP runtime that no site and no server default selects. A runtime with users explains them instead: the sites by name, or the server default. A site whose PHP transition is incomplete also blocks PHP removal until it is finished or reversed in the site's Settings.

The review names the exact catalog build, the profile generation and the native files it deletes. Apply rechecks the profile, every site's PHP wrappers, the site pool configuration and the server defaults under the mutation lock, stops the diagnostic master, deletes only the convention's files, removes the profile's generations and collects the store paths that become unreachable. Other runtimes and their generations stay. A runtime used by a change prepared from another controller is refused when the body rechecks it, so two controllers cannot strand a site's selection.

## Catalog updates

When a Barectl release ships a newer catalog build for an installed entry, **Server Advanced → PHP versions** shows **Update available** with the old and new versions. The same list covers the stack's tools from the last discovery; Caddy and HAProxy updates name every site, because restarting them reaches every site. One review prepared from either runtime page or **Server Advanced → Software catalog** covers every installed entry with an older build.

A PHP update keeps requests served through [ADR 0038](adr/0038-drain-site-php-through-private-haproxy.md): each affected site moves to the other installed PHP runtime through the same private-admission drain as a site PHP change, the updated profile becomes the new generation, its diagnostic master restarts and verifies, and each site moves back. The update is refused when a PHP runtime with sites has no other installed PHP runtime to hold them. Caddy and HAProxy restart only when their own builds change, and the review lists that. A build that fails its preflight check is refused before any profile or site changes, so the previous generation keeps serving. A failure after a profile changes reports incomplete: every site keeps serving, the previous generation stays installed, and the site's Settings finishes or reverses its own selection once the build is repaired. After the update verifies, older generations are collected while the active build and its predecessor stay as rollback candidates.

A PHP runtime also offers **Revert runtime to its previous build** while its Nix profile has an earlier generation that is a known catalog build. The review names both builds and the sites that select the runtime; apply uses the same switch-and-drain protocol as an update and keeps the replaced generation installed. The action is refused when the earlier generation is absent or unknown, when a site's transition is incomplete, or when an affected site has no other installed PHP runtime to hold it during the switch. A build that an automatic update installed returns with the phpredis build that loads in it. A revert also pauses [automatic updates](#automatic-updates), so the next run does not install the same build again.

## Automatic updates

**Server Settings → Automatic runtime and tool updates** lets the server install newer builds of its installed release lines on its own, such as PHP 8.4.28 to 8.4.29. It covers PHP, Node.js, Caddy, HAProxy, Composer, WP-CLI and restic ([release lines](adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md#decision), [ADR 0045](adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md)). An Administrator chooses a day, a time and a time zone. The review is Shared: it names the installed versions and tools, the sites that use them and the sites a Caddy or HAProxy restart interrupts, and it covers sites added later. Viewers and Site operators can read the schedule and cannot change it. Upgrade every controller first: an older one reports an automatically installed build as unknown.

The server runs from its own systemd timer, so the dashboard can be closed. Each run:

1. waits up to one hour for Ubuntu's own updates to finish ([run order](adr/0046-run-scheduled-maintenance-in-one-order.md));
2. reads the NixOS release its channel names now, and stops when every installed build is in it or is held on a release line it does not have;
3. otherwise finds the release's own builds and refuses one that belongs to another release line, is older, or is not in the release's list;
4. downloads each build and refuses one without a valid signature from the official Nix cache;
5. tests the build: PHP and Caddy with the server's own configuration, HAProxy with every site's, phpredis in its PHP, and Composer and WP-CLI under every installed PHP;
6. waits again for Ubuntu's updates if they started meanwhile, with what is left of the same hour, and stops when less than 30 minutes remain of the run's own time limit, so a slow download leaves the schedule on and the sites untouched;
7. takes the shared lock and the deployment lock of each site it moves or interrupts, reads the server again and pauses its own schedule;
8. moves each site to the other installed PHP version and back, with the same drain, pauses and checks as a [catalog update](#catalog-updates), replaces the command tools, restarts Caddy and then HAProxy, one site at a time, when they have a new build, and turns the schedule on again. A deployment that starts meanwhile is refused.

It never changes a release line or the Nix release. The page shows the day the NixOS release stops getting security fixes ([seven months after it appears](https://nixos.org/blog/announcements/2026/nixos-2611/)) and asks the operator to upgrade Barectl; in the last month and after, this is a warning. After that day runs find nothing newer until Barectl moves to the next release and the schedule is reviewed again.

Sites stop answering for a moment while Caddy or their HAProxy restarts. The run first records how each site answers its readiness path, and asks again for a few seconds before it counts a site as failing. Afterwards a site that passed must pass again, a site that gave only an error or maintenance page must still give an HTTP status, and Caddy must answer a request on port 80 for a name no site has, also on a server without sites. Otherwise the previous build returns. A site that fails its check before and after is named in the result and changes nothing else. When Caddy gives no answer before the update, the run leaves it alone and says so. HAProxy stays on 3.3 for now, because the channel has only 3.5, which [stops existing sites](https://github.com/rajandangi/barectl/issues/625). A server still on restic 0.18 moves to 0.20 through **Update available**. Neither makes a run read as failed.

It updates PHP and phpredis only together. A PHP version with sites is updated only while the other PHP version is installed; the page says so and links to **Add PHP version**. Node.js is replaced in place and running processes keep the build they started with.

The page shows the schedule, the next run in the schedule's zone and in UTC, and what the last run did with each version. It reads them from the server's units, timer and journal, so a fresh controller shows the same. [Jobs](server-jobs.md) lists the schedule with its next run, its last result and the reason a run was skipped.

| What happened | What the server does |
| --- | --- |
| Ubuntu's updates outlasted the wait, or another change, a revert window, package maintenance, or a site backup, copy, check or cleanup was active | Changes nothing. The next run tries again. |
| Too little time was left to install what was downloaded | Changes nothing more. The next run tries again. |
| The release could not be read, or a build was refused or failed its test | Changes nothing for that version or tool. The next run tries again. |
| An update failed after it began, or the run was stopped | Puts the previous build and every site back, restarts Caddy or HAProxy on it, and the schedule stays paused. A PHP site that cannot return keeps serving where it is. After a failed Caddy or HAProxy rollback sites can be down. The run says so in both cases. |
| The previous build is back, but the failed one could not be deleted | Serves every site from the previous build and leaves the schedule paused. **Revert** can offer the failed build later. |
| The run was killed, or the server rebooted or lost power during an update | Puts nothing back, and the schedule stays paused. During a PHP update every site keeps serving from the version it was on. During a Caddy or HAProxy restart its sites can be down. Check that each site answers and its PHP version, then resume. |
| An operator reverted a PHP build | Pauses the schedule. |
| The server was off at the scheduled time | Waits for the next scheduled time. |

A paused schedule keeps its files and runs nothing until **Resume automatic updates** is reviewed and applied. A local time the clock skips does not run that day; a repeated time runs once. A schedule another Barectl version set up keeps running, and the page asks for a new review. A schedule whose files were edited is **Outside supported settings** and blocks only this setting; the page names the commands that remove those files, and the schedule can then be turned on again. When the runtimes or the backups could not be read, automatic updates can be turned off and not on, because the review could not name what a run changes. While Ubuntu installs updates, or while Caddy is down, the page and Jobs still show the schedules and say what to do before they can be changed. Two controllers cannot both apply a review of the same schedule: the second finds other files and changes nothing.

Without a controller, an administrator reads the schedule with `systemctl list-timers barectl-maintenance-runtimes.timer`, its runs with `journalctl -u barectl-maintenance-runtimes.service`, and pauses it with `systemctl disable --now barectl-maintenance-runtimes.timer`.
