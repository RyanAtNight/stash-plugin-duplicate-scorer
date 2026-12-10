(function () {
  "use strict";

  var PLUGIN_ID = "DuplicateScorer";
  // Stash's server owns /plugin/<id>/..., so reloading the old page address
  // returned a bare "404 page not found". This path is served by the web app.
  var PLUGIN_ROUTE = "/duplicate-scorer";
  var LEGACY_ROUTE = "/plugin/" + PLUGIN_ID;
  var RESULTS_URL = "/plugin/" + PLUGIN_ID + "/assets/results.json";

  var React = PluginApi.React;
  var useState = React.useState;
  var useEffect = React.useEffect;
  var useRef = React.useRef;
  var ACTIVE_JOB_KEY = "DuplicateScorer.activeJob";
  var activeJob = null;
  var pendingStart = null;
  try {
    activeJob = JSON.parse(sessionStorage.getItem(ACTIVE_JOB_KEY));
  } catch (error) {
    // Session storage may be disabled; navigation still works within this session.
  }

  function saveActiveJob(job) {
    activeJob = job;
    try {
      if (job) sessionStorage.setItem(ACTIVE_JOB_KEY, JSON.stringify(job));
      else sessionStorage.removeItem(ACTIVE_JOB_KEY);
    } catch (error) {
      // Keep the in-memory job when storage is unavailable.
    }
  }

  function fetchJSON(url, options) {
    var controller = new AbortController();
    var timeout = setTimeout(function () {
      controller.abort();
    }, 15000);
    return fetch(url, Object.assign({}, options, { signal: controller.signal }))
      .then(function (response) {
        if (response.status === 404 && url.indexOf(RESULTS_URL) === 0) return null;
        if (!response.ok) throw new Error("Stash returned HTTP " + response.status + ".");
        return response.json();
      })
      .finally(function () {
        clearTimeout(timeout);
      });
  }

  function graphql(query, variables) {
    return fetchJSON("/graphql", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: query, variables: variables || {} }),
    }).then(function (payload) {
      if (payload.errors && payload.errors.length) {
        throw new Error(
          payload.errors
            .map(function (error) {
              return error.message;
            })
            .join(" "),
        );
      }
      if (!payload.data) throw new Error("Stash returned no data.");
      return payload.data;
    });
  }

  function formatWeightLabel(key) {
    if (key === "bitrate_per_mp_at_30fps") return "Bitrate/MP at 30 FPS";
    if (key === "frame_rate") return "Frame Rate";
    return key.charAt(0).toUpperCase() + key.slice(1);
  }

  function formatSize(bytes) {
    if (!bytes) return "0 B";
    var gb = bytes / (1024 * 1024 * 1024);
    if (gb >= 1) return gb.toFixed(2) + " GB";
    var mb = bytes / (1024 * 1024);
    return mb.toFixed(1) + " MB";
  }

  function formatAge(timestamp, now) {
    var then = new Date(timestamp).getTime();
    if (!isFinite(then)) return "unknown age";
    var minutes = Math.max(0, Math.floor(((now || Date.now()) - then) / 60000));
    if (minutes < 1) return "just now";
    if (minutes < 60) return minutes + (minutes === 1 ? " minute ago" : " minutes ago");
    var hours = Math.floor(minutes / 60);
    if (hours < 48) return hours + (hours === 1 ? " hour ago" : " hours ago");
    return Math.floor(hours / 24) + " days ago";
  }

  function formatDuration(seconds) {
    if (!seconds) return "0:00";
    var m = Math.floor(seconds / 60);
    var s = Math.floor(seconds % 60);
    return m + ":" + (s < 10 ? "0" : "") + s;
  }

  // Run a plugin task via runPluginTask mutation (async, returns job ID)
  function runPluginTask(taskName, mode, requestId) {
    return graphql(
      "mutation RunPluginTask($plugin_id: ID!, $task_name: String!, $args: Map!) { runPluginTask(plugin_id: $plugin_id, task_name: $task_name, args_map: $args) }",
      { plugin_id: PLUGIN_ID, task_name: taskName, args: { mode: mode, request_id: requestId } },
    ).then(function (data) {
      if (data.runPluginTask == null) throw new Error("Stash did not return a job ID.");
      return String(data.runPluginTask);
    });
  }

  // Poll job queue to check if our job is still running
  function checkJobDone(jobId) {
    return graphql(
      "query FindJob($id: ID!) { findJob(input: { id: $id }) { id status progress error } }",
      { id: jobId },
    ).then(function (data) {
      var job = data.findJob;
      if (!job) return { done: true, progress: 1 };
      if (job.status === "FAILED" || job.status === "CANCELLED") {
        return { done: true, error: job.error || "Task " + job.status.toLowerCase() + "." };
      }
      return { done: job.status === "FINISHED", progress: job.progress || 0, status: job.status };
    });
  }

  function loadResults() {
    return fetchJSON(RESULTS_URL + "?t=" + Date.now(), { cache: "no-store" });
  }

  function openResultsPage() {
    if (window.location.pathname === PLUGIN_ROUTE) return;
    window.history.pushState(null, "", PLUGIN_ROUTE);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }

  function addTaskResultsLink(props) {
    if (!props.settingProps || props.settingProps.heading !== PLUGIN_ID) return [props];
    var tasks = React.Children.toArray(props.children);
    var isTaskGroup = tasks.some(function (child) {
      return child && child.props && child.props.heading === "Dry Run Report";
    });
    if (!isTaskGroup) return [props];

    return [
      Object.assign({}, props, {
        children: React.createElement(
          React.Fragment,
          null,
          props.children,
          React.createElement(
            PluginApi.components.Setting,
            { heading: "View Results" },
            React.createElement(
              "button",
              {
                type: "button",
                className: "btn btn-primary btn-sm",
                onClick: openResultsPage,
              },
              "View Results",
            ),
          ),
        ),
      }),
    ];
  }

  function SceneRow(props) {
    var scene = props.scene;
    var action = props.action;
    var isKeep = action === "KEEP";
    var isSkip = action === "SKIP";

    return React.createElement(
      "tr",
      { className: isKeep ? "ds-row-keep" : isSkip ? "ds-row-keep" : "ds-row-delete" },
      React.createElement(
        "td",
        { className: "ds-action ds-action-" + (isKeep ? "keep" : isSkip ? "keep" : "delete") },
        action,
      ),
      React.createElement("td", { className: "ds-score" }, scene.score.toFixed(1)),
      React.createElement(
        "td",
        null,
        React.createElement(
          "a",
          { href: "/scenes/" + scene.id, target: "_blank", rel: "noopener" },
          scene.id,
        ),
      ),
      React.createElement("td", null, scene.width + "x" + scene.height),
      React.createElement("td", null, scene.codec),
      React.createElement("td", null, scene.bitrate_mbps + " Mbps"),
      React.createElement("td", null, scene.bitrate_per_mp_at_30fps + " Mbps/MP@30"),
      React.createElement("td", null, scene.frame_rate + " fps"),
      React.createElement("td", null, formatDuration(scene.duration)),
      React.createElement("td", null, formatSize(scene.size_bytes)),
      React.createElement("td", null, scene.play_count),
      React.createElement("td", null, scene.o_counter),
    );
  }

  function coverImageURL(cover) {
    if (!cover || !cover.url) return null;
    try {
      // Backend requests may use 127.0.0.1 while the browser uses localhost or a LAN host.
      // Keep the browser's origin so its Stash login cookie accompanies the image.
      var url = new URL(cover.url, window.location.href);
      return url.pathname + url.search;
    } catch (error) {
      return null;
    }
  }

  function GroupTitleLink(props) {
    var group = props.group;
    var visibleState = useState(false);
    var visible = visibleState[0];
    var setVisible = visibleState[1];
    var failedState = useState(false);
    var failed = failedState[0];
    var setFailed = failedState[1];
    var tooltipId = "ds-cover-" + group.keep.id;
    var cover = group.cover;
    var imageURL = coverImageURL(cover);
    return React.createElement(
      "span",
      {
        className: "ds-cover-link",
        onMouseEnter: function () {
          setVisible(true);
        },
        onMouseLeave: function () {
          setVisible(false);
        },
      },
      React.createElement(
        "a",
        {
          href: "/scenes/" + group.keep.id,
          target: "_blank",
          rel: "noopener",
          "aria-describedby": visible ? tooltipId : undefined,
          onFocus: function () {
            setVisible(true);
          },
          onBlur: function () {
            setVisible(false);
          },
          onKeyDown: function (event) {
            if (event.key === "Escape") setVisible(false);
          },
        },
        group.title || "(untitled)",
      ),
      visible
        ? React.createElement(
            "span",
            { id: tooltipId, role: "tooltip", className: "ds-cover-tooltip" },
            imageURL && !failed
              ? React.createElement("img", {
                  src: imageURL,
                  alt: "Cover from organized scene " + cover.scene_id,
                  onError: function () {
                    setFailed(true);
                  },
                })
              : cover
                ? "Cover unavailable."
                : "No organized scene cover available.",
          )
        : null,
    );
  }

  function GroupTable(props) {
    var group = props.group;
    var index = props.index;
    var skipped = !!group.skipped;

    var rows = [];
    rows.push(
      React.createElement(SceneRow, {
        key: "keep-" + group.keep.id,
        scene: group.keep,
        action: skipped ? "SKIP" : "KEEP",
      }),
    );
    group.delete.forEach(function (scene) {
      rows.push(
        React.createElement(SceneRow, {
          key: "del-" + scene.id,
          scene: scene,
          action: "DELETE",
        }),
      );
    });

    return React.createElement(
      "div",
      { className: "ds-group" },
      React.createElement(
        "h3",
        { className: "ds-group-title" },
        "Group " + (index + 1) + ": ",
        React.createElement(GroupTitleLink, { key: group.cover && group.cover.url, group: group }),
      ),
      group.selection_policy
        ? React.createElement("p", { className: "ds-empty" }, group.selection_policy)
        : null,
      skipped
        ? React.createElement(
            "p",
            { className: "ds-empty" },
            "Skipped: ",
            group.skipped_reason,
            group.skipped_path ? " (" + group.skipped_path + ")" : "",
          )
        : null,
      React.createElement(
        "div",
        { className: "ds-table-scroll" },
        React.createElement(
          "table",
          { className: "ds-table" },
          React.createElement(
            "colgroup",
            null,
            [7, 6, 6, 10, 6, 10, 15, 8, 8, 10, 8, 6].map(function (width, i) {
              return React.createElement("col", { key: i, style: { width: width + "%" } });
            }),
          ),
          React.createElement(
            "thead",
            null,
            React.createElement(
              "tr",
              null,
              React.createElement("th", null, "Action"),
              React.createElement("th", null, "Score"),
              React.createElement("th", null, "ID"),
              React.createElement("th", null, "Resolution"),
              React.createElement("th", null, "Codec"),
              React.createElement("th", null, "Bitrate"),
              React.createElement("th", null, "Bitrate/MP@30"),
              React.createElement("th", null, "FPS"),
              React.createElement("th", null, "Duration"),
              React.createElement("th", null, "Size"),
              React.createElement("th", null, "Plays"),
              React.createElement("th", null, "O"),
            ),
          ),
          React.createElement("tbody", null, rows),
        ),
      ),
    );
  }

  function ResultsPage() {
    var resultsState = useState(null);
    var results = resultsState[0];
    var setResults = resultsState[1];

    var runningState = useState(false);
    var running = runningState[0];
    var setRunning = runningState[1];

    var progressState = useState(0);
    var progress = progressState[0];
    var setProgress = progressState[1];

    var filterState = useState("");
    var filter = filterState[0];
    var setFilter = filterState[1];
    var methodState = useState("phash");
    var previewMethod = methodState[0];
    var setPreviewMethod = methodState[1];

    var errorState = useState("");
    var error = errorState[0];
    var setError = errorState[1];
    var messageState = useState("");
    var message = messageState[0];
    var setMessage = messageState[1];

    var loadingState = useState(true);
    var loading = loadingState[0];
    var setLoading = loadingState[1];
    // request_id of the report produced by a task watched on this page.
    var freshState = useState(null);
    var freshRequestId = freshState[0];
    var setFreshRequestId = freshState[1];

    var timerRef = useRef(null);
    var mountedRef = useRef(false);

    // Resume this tab's task after navigating away and back.
    useEffect(function () {
      mountedRef.current = true;
      loadResults()
        .then(function (data) {
          if (mountedRef.current)
            setResults(function (current) {
              return current || data;
            });
        })
        .catch(function (error) {
          if (mountedRef.current) setError("Could not load results: " + error.message);
        })
        .finally(function () {
          if (mountedRef.current) setLoading(false);
        });
      if (pendingStart) {
        setRunning(true);
        pendingStart.then(function () {
          if (!mountedRef.current) return;
          if (activeJob) watchJob(activeJob);
          else {
            setRunning(false);
            setError("Task could not be started. Check Stash's task log before retrying.");
          }
        });
      } else if (activeJob) watchJob(activeJob);
      return function () {
        mountedRef.current = false;
        if (timerRef.current) clearTimeout(timerRef.current);
      };
    }, []);

    function watchJob(job) {
      if (!mountedRef.current) return;
      if (timerRef.current) clearTimeout(timerRef.current);
      setRunning(true);
      setError("");
      var failures = 0;
      var reportAttempts = 0;
      function finish(error) {
        saveActiveJob(null);
        setRunning(false);
        setMessage("");
        if (error) setError(error);
      }
      function poll() {
        checkJobDone(job.id)
          .then(function (status) {
            if (!mountedRef.current) return;
            setProgress(Math.max(0, Math.min(status.done ? 1 : 0.99, status.progress || 0)));
            var applyingTags = job.mode === "scan_phash" || job.mode === "scan_metadata";
            setMessage(
              status.status === "READY"
                ? "Queued…"
                : applyingTags && status.progress >= 0.9
                  ? "Finishing tag updates. Other plugins triggered by scene updates can make this take several minutes…"
                  : "Running…",
            );
            if (status.error) {
              finish(status.error);
              return;
            }
            if (status.done) {
              setMessage("Loading completed report…");
              return loadResults().then(function (data) {
                if (!mountedRef.current) return;
                failures = 0;
                if (data && data.request_id === job.requestId) {
                  setResults(data);
                  setFreshRequestId(data.request_id);
                  finish();
                } else if (++reportAttempts >= 5) {
                  finish(
                    "The task ended without a new report. Previous results are shown below; check Stash's task log.",
                  );
                } else {
                  timerRef.current = setTimeout(poll, 1500);
                }
              });
            }
            failures = 0;
            timerRef.current = setTimeout(poll, 1500);
          })
          .catch(function (error) {
            if (!mountedRef.current) return;
            failures += 1;
            if (failures >= 3) {
              setRunning(false);
              setError(
                "Could not check the task: " +
                  error.message +
                  " Use Check task again to reconnect.",
              );
            } else {
              setMessage("Connection interrupted; retrying…");
              timerRef.current = setTimeout(poll, 3000);
            }
          });
      }
      poll();
    }

    function handleTask(taskName, mode) {
      if (activeJob || pendingStart) return;
      setRunning(true);
      setProgress(0);
      setError("");
      setMessage("Starting…");
      var requestId = Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
      pendingStart = runPluginTask(taskName, mode, requestId)
        .then(function (jobId) {
          saveActiveJob({ id: jobId, requestId: requestId, mode: mode });
          pendingStart = null;
          if (mountedRef.current) watchJob(activeJob);
        })
        .catch(function (error) {
          pendingStart = null;
          if (mountedRef.current) {
            setRunning(false);
            setError("Could not start task: " + error.message);
          }
        });
    }

    function handleDryRun() {
      handleTask(
        previewMethod === "metadata" ? "Dry Run Report (metadata)" : "Dry Run Report",
        previewMethod === "metadata" ? "dry_run_metadata" : "dry_run",
      );
    }

    function handleScanPhash() {
      handleTask("Scan Duplicates (phash)", "scan_phash");
    }

    function handleScanMetadata() {
      handleTask("Scan Duplicates (metadata)", "scan_metadata");
    }

    // Header with buttons
    var header = React.createElement(
      "div",
      { className: "ds-header" },
      React.createElement("h2", null, "DuplicateScorer"),
      React.createElement(
        "div",
        { className: "ds-buttons" },
        React.createElement(
          "select",
          {
            className: "ds-preview-method",
            "aria-label": "Dry run matching method",
            value: previewMethod,
            disabled: running || !!activeJob,
            onChange: function (event) {
              setPreviewMethod(event.target.value);
            },
          },
          React.createElement("option", { value: "phash" }, "Preview: phash matching"),
          React.createElement("option", { value: "metadata" }, "Preview: metadata matching"),
        ),
        React.createElement(
          "button",
          {
            className: "ds-btn ds-btn-primary",
            onClick: handleDryRun,
            disabled: running || !!activeJob,
          },
          "Dry Run",
        ),
        React.createElement(
          "button",
          {
            className: "ds-btn ds-btn-scan",
            onClick: handleScanPhash,
            disabled: running || !!activeJob,
          },
          "Scan (phash)",
        ),
        React.createElement(
          "button",
          {
            className: "ds-btn ds-btn-scan",
            onClick: handleScanMetadata,
            disabled: running || !!activeJob,
          },
          "Scan (metadata)",
        ),
      ),
    );

    var errorNotice = error
      ? React.createElement(
          "div",
          { className: "ds-error", role: "alert" },
          React.createElement("p", null, error),
          activeJob && !running
            ? React.createElement(
                "button",
                {
                  className: "ds-btn",
                  onClick: function () {
                    watchJob(activeJob);
                  },
                },
                "Check task again",
              )
            : null,
        )
      : null;

    // Running indicator
    if (running) {
      var pct = Math.round(progress * 100);
      return React.createElement(
        "div",
        { className: "ds-container" },
        header,
        React.createElement(
          "div",
          { className: "ds-running" },
          React.createElement(
            "div",
            { className: "ds-progress-bar" },
            React.createElement("div", {
              className: "ds-progress-fill",
              style: { width: pct + "%" },
            }),
          ),
          React.createElement("p", { role: "status" }, message + " " + pct + "%"),
        ),
      );
    }

    // No results yet
    if (!results) {
      return React.createElement(
        "div",
        { className: "ds-container" },
        header,
        errorNotice,
        React.createElement(
          "p",
          { className: "ds-empty", role: loading ? "status" : undefined },
          loading
            ? "Loading the last saved report…"
            : "No results yet. Click Dry Run to scan for duplicates.",
        ),
      );
    }

    var isFresh = !!freshRequestId && results.request_id === freshRequestId;
    var reportAge = isFresh
      ? "New report from the run you just started."
      : "Saved report from an earlier run (" + formatAge(results.timestamp) + "). Click Dry Run for a new one.";

    // Filter groups
    var filteredGroups = results.groups;
    if (filter) {
      var lowerFilter = filter.toLowerCase();
      filteredGroups = results.groups.filter(function (g) {
        if (g.title.toLowerCase().indexOf(lowerFilter) !== -1) return true;
        if (String(g.keep.id) === filter) return true;
        for (var i = 0; i < g.delete.length; i++) {
          if (String(g.delete[i].id) === filter) return true;
        }
        return false;
      });
    }

    return React.createElement(
      "div",
      { className: "ds-container" },
      header,
      errorNotice,
      React.createElement(
        "div",
        { className: "ds-summary" },
        React.createElement(
          "span",
          { className: "ds-mode" },
          (results.mode === "dry_run" ? "Dry Run" : "Scan") +
            " · " +
            (results.scan_method === "metadata" ? "Metadata" : "phash"),
        ),
        " | ",
        React.createElement("strong", null, results.total_groups),
        " groups | ",
        React.createElement("strong", null, results.total_tagged),
        " to delete | ",
        results.skipped_groups
          ? React.createElement(
              React.Fragment,
              null,
              React.createElement("strong", null, results.skipped_groups),
              " skipped | ",
            )
          : null,
        React.createElement("strong", null, results.total_savings_gb + " GB"),
        " savings | ",
        React.createElement(
          "span",
          { className: "ds-timestamp" },
          new Date(results.timestamp).toLocaleString(),
        ),
      ),
      React.createElement(
        "div",
        { className: "ds-report-age " + (isFresh ? "ds-report-fresh" : "ds-report-saved") },
        reportAge,
      ),
      React.createElement(
        "div",
        { className: "ds-weights" },
        "Weights: ",
        Object.keys(results.weights)
          .map(function (k) {
            return formatWeightLabel(k) + "=" + results.weights[k];
          })
          .join(", "),
      ),
      React.createElement(
        "div",
        { className: "ds-filter" },
        React.createElement("input", {
          type: "text",
          placeholder: "Filter by title or scene ID...",
          value: filter,
          onChange: function (e) {
            setFilter(e.target.value);
          },
          className: "ds-filter-input",
        }),
        filter
          ? React.createElement(
              "span",
              { className: "ds-filter-count" },
              " Showing " + filteredGroups.length + " of " + results.total_groups,
            )
          : null,
      ),
      results.stale_tagged_ids && results.stale_tagged_ids.length
        ? React.createElement(
            "div",
            { className: "ds-tag-notice" },
            results.mode === "dry_run"
              ? results.stale_tagged_ids.length +
                  " scenes still have obsolete deletion tags. Run a scan before merging to remove them. Dry Run has changed no tags."
              : "Removed " +
                  results.stale_tagged_ids.length +
                  " obsolete deletion tags during this scan.",
            React.createElement(
              "details",
              null,
              React.createElement("summary", null, "Show scenes"),
              results.stale_tagged_ids.map(function (id) {
                return React.createElement(
                  "a",
                  {
                    key: id,
                    href: "/scenes/" + id,
                    target: "_blank",
                    rel: "noopener",
                    style: { marginRight: "12px" },
                  },
                  id,
                );
              }),
            ),
          )
        : null,
      results.groups.length === 0
        ? React.createElement(
            "p",
            { className: "ds-empty" },
            "No duplicate groups found in this scan.",
          )
        : null,
      filteredGroups.map(function (group, i) {
        return React.createElement(GroupTable, {
          key: "group-" + group.keep.id,
          group: group,
          index: i,
        });
      }),
    );
  }

  PluginApi.register.route(PLUGIN_ROUTE, ResultsPage);
  // Keep in-app links and history entries to the old address working.
  PluginApi.register.route(LEGACY_ROUTE, function LegacyRedirect() {
    return React.createElement(PluginApi.libraries.ReactRouterDOM.Redirect, { to: PLUGIN_ROUTE });
  });

  PluginApi.patch.before("MainNavBar.UtilityItems", function (props) {
    var NavLink = PluginApi.libraries.ReactRouterDOM.NavLink;
    return [
      Object.assign({}, props, {
        children: React.createElement(
          React.Fragment,
          null,
          props.children,
          React.createElement(
            NavLink,
            {
              to: PLUGIN_ROUTE,
              className: "nav-utility ds-nav-link",
              title: "Review duplicate scenes",
            },
            "DuplicateScorer",
          ),
        ),
      }),
    ];
  });

  PluginApi.patch.before("SettingGroup", addTaskResultsLink);
})();
