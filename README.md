# sense-rtmon

RTMon generates Grafana dashboards for the network services provisioned by the SENSE Orchestrator. It polls SENSE-O for
tasks assigned to it, fetches the manifest of each service instance, and renders one dashboard per instance covering the
whole provisioned path rather than one site at a time.

RTMon measures nothing of its own. Panels are assembled from what each domain already publishes: the per-site Prometheus
exporters, the SiteRM frontend of each site on the path, and the manifest.

## Layout

| Path                                      | Contents                                                                      |
| ----------------------------------------- | ----------------------------------------------------------------------------- |
| `autogole-api/src/python/RTMon/worker.py` | The main loop: task polling, dashboard lifecycle, retention, retirement       |
| `autogole-api/src/python/RTMonLibs/`      | SENSE-O, SiteRM, Grafana and Prometheus clients, template rendering, warnings |
| `autogole-api/src/templates/`             | Exported Grafana panel and dashboard JSON, with `REPLACEME` placeholders      |
| `autogole-api/packaging/`                 | Dockerfile, the three entry points, and the default `/etc` files              |
| `autogole-api/src/topology/`              | Built topology viewer page, served by `RTMon-Http` under `/topology/`         |
| `standarts/`                              | pylint and codespell configuration, used by CI and by `linter.sh`             |
| `test/`                                   | Standalone diagram and topology fixtures                                      |

## Processes

`setup.py` installs three entry points. In the container all three come from one image, started under supervisord.

| Entry point    | Role                                                                                                                                  |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `RTMon-Daemon` | The worker. One cycle every `sleep_timer` seconds                                                                                     |
| `RTMon-Http`   | Read-only API serving the cached SiteRM action results, for the Grafana Infinity datasource. Off unless `http_api_enabled` is true    |
| `RTMon-Health` | Kubernetes probe. `--mode liveness` reports whether cycles still complete, `--mode readiness` whether every orchestrator is reachable |

The two probe modes are deliberately separate. A remote outage marks the pod NotReady without restarting it, because a
restart cannot fix someone else's frontend.

## Configuration

One file, `/etc/rtmon.yaml`. The defaults live in `autogole-api/packaging/files/etc/rtmon.yaml`, which documents every
key. In a cluster the file is mounted from a Secret, so a new key added here does nothing until the Secret carries it.

Keys worth reading before a first deployment:

| Key                             | Why                                                                                                                                                                                                            |
| ------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `grafana_folder`, `grafana_dev` | Together they form the deployment name, and that one string is the Grafana folder, the name RTMon registers with SENSE-O, and the task filter. Setting `grafana_dev` therefore isolates an instance completely |
| `senseo_assignee`               | The tag RTMon asks SENSE-O for tasks under. It must match the orchestrator's RTMon addon. A tag SENSE-O does not know returns an empty list rather than an error, so a typo looks like having no work          |
| `sense_endpoints`               | Each orchestrator and its auth file                                                                                                                                                                            |
| `template_tag`                  | Written onto every dashboard. Bumping it rebuilds all of them in place                                                                                                                                         |
| `hostcert`, `hostkey`           | Client certificate for SiteRM. It has to be authorized by every frontend on the path                                                                                                                           |
| `siterm_actions_enabled`        | Debug actions submitted straight to a SiteRM. When false they are advertised to SENSE-O as `(temporarily off)`, rather than accepting a test that never runs                                                   |

## Topology diagrams

Every dashboard opens with a topology view of the provisioned path. `topdiagrams` in `rtmon.yaml` selects which of the
two are drawn — `Mermaid`, `Topology`, or `Both`.

|              |                                                                                                                     |
| ------------ | ------------------------------------------------------------------------------------------------------------------- |
| **Mermaid**  | The complete graph: every port, VLAN, address and BGP peer. Rendered inline by the `jdbranham-diagram-panel` plugin |
| **Topology** | The same path at device level, grouped by site, interactive (pan, zoom, drag) and exportable to draw.io             |

Whatever `topdiagrams` is set to, **the Mermaid walk always runs**: `findorder()` consumes `manifest["Ports"]` as it
goes, so there is exactly one walk available, and it is what fills `orderlist`. The topology is drawn from the model that
walk leaves behind, which is also why the two panels cannot disagree.

The topology panel is **off until `topology_url` is set.** `RTMonLibs/Topology.py` turns `orderlist` into a
`{nodes, edges}` graph, writes it to `<workdir>/topology/<uid>.json`, and points the panel's iframe at
`<topology_url>/topology/embed.html?data=data/<uid>.json&theme=<topology_theme>`. `RTMon-Http` serves both the viewer and
the graphs under `/topology/`, unauthenticated like the iframe that loads them, so `http_api_enabled` must be on and
`topology_url` must be the URL a browser reaches `RTMon-Http` on. Graph files are removed with their dashboards.

The viewer, `autogole-api/src/topology/embed.html`, is a single self-contained React Flow page built from
[reactflow-topology](https://github.com/groundsada/reactflow-topology) (`npx vite build -c vite.embed.config.ts`, then copy
`dist-embed/embed.html`). `test/test_topology.py` checks the graph against the path fixtures in `test/`.

Grafana must set `disable_sanitize_html = true` (or `GF_PANELS_DISABLE_SANITIZE_HTML=true`) for the panel's iframe to
survive; without it the panel renders empty.

## Building

The Dockerfile clones the source from GitHub rather than copying the build context, so a change has to be pushed before
an image can contain it.

```sh
cd autogole-api/packaging
./build.sh
```

`build.sh` builds `linux/amd64` with no cache. Add `--build-arg RTMON_BRANCH=<branch>` to build something other than
`master`.

`docker-hub-upload.sh` pushes `<tag>-<date>` and then the moving `<tag>`, defaulting to `dev`. Production pulls `:dev`
with `imagePullPolicy: Always`, so a test image should be pushed under a dated tag directly instead of through this
script.

`packaging/start-dev.sh` runs the built image locally with the repository, the config files and the certificates bind
mounted. Deployment manifests are not in this repository.

## Linting

`./linter.sh` runs pylint, isort, pyink and yamllint over the files in `git diff`, using this repository's own pylint
configuration. CI runs super-linter with `VALIDATE_ALL_CODEBASE: false`, so it checks only the files a change touches.
An untouched file with existing findings stays green until something edits it.
