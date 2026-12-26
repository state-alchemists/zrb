let _ganttRenderCount = 0;
let _taskGraphRenderCount = 0;
let _taskGraphDefinition = "";

const CURRENT_SESSION = {
    async startPolling() {
        const resultTextarea = document.getElementById("result-textarea");
        const logTextarea = document.getElementById("log-textarea");
        const submitTaskForm = document.getElementById("submit-task-form");
        let isFinished = false;
        let isInputUpdated = false;
        let errorCount = 0;
        // Polls in a row that found the run unfinished with nothing running it.
        let deadPollCount = 0;
        while (!isFinished) {
            try {
                const data = await this.getCurrentSession();
                if (!isInputUpdated) {
                    const dataInputs = data.input;
                    for (const inputName in dataInputs) {
                        const inputValue = dataInputs[inputName];
                        const input = submitTaskForm.querySelector(`[name="${inputName}"]`);
                        if (input) {
                            input.value = inputValue;
                        }
                    }
                    isInputUpdated = true;
                }
                const resultLineCount = data.final_result.split("\n").length;
                resultTextarea.rows = resultLineCount <= 5 ? resultLineCount : 5;
                resultTextarea.value = data.final_result;
                const isLogAtBottom = logTextarea.scrollHeight - logTextarea.scrollTop - logTextarea.clientHeight < 8;
                logTextarea.value = data.log.join("");
                if (isLogAtBottom) {
                    logTextarea.scrollTop = logTextarea.scrollHeight;
                }
                // A run whose server stopped stays unfinished on disk forever.
                // The server says whether it still runs this session; asking
                // twice, a second apart, rules out the moment between a run's
                // last write and its end.
                deadPollCount = (data.finished || data.is_running !== false) ? 0 : deadPollCount + 1;
                const isInterrupted = deadPollCount >= 2;
                await this.showTaskGraph(data.task_status, isInterrupted);
                await this.showCurrentSession(data.task_status, isInterrupted);
                document.getElementById("session-interrupted").hidden = !isInterrupted;
                if (data.finished || isInterrupted) {
                    isFinished = true;
                } else {
                    await UTIL.delay(deadPollCount > 0 ? 1000 : 200);
                }
            } catch (error) {
                console.error("Error fetching session status:", error);
                errorCount++;
                if (errorCount > 5) {
                    console.error("Exceeding maximum error count, quitting");
                    return;
                }
                await UTIL.delay(500);
            }
        }
    },

    async getCurrentSession() {
        const response = await fetch(`${cfg.SESSION_API_URL}${cfg.SESSION_NAME}`, {
            method: "GET",
            headers: { "Content-Type": "application/json" },
        });
        return await response.json();
    },

    async showCurrentSession(allTaskStatus, isInterrupted) {
        const ganttDiv = document.getElementById("history-gantt");
        if (!ganttDiv) return;
        if (typeof mermaid === "undefined") return;
        const definition = this.buildGanttDefinition(allTaskStatus, isInterrupted);
        if (!definition) return;
        try {
            _ganttRenderCount++;
            const { svg } = await mermaid.render(`gantt-${_ganttRenderCount}`, definition);
            ganttDiv.innerHTML = svg;
        } catch (e) {
            console.error("Mermaid render error:", e);
        }
    },

    async showTaskGraph(allTaskStatus, isInterrupted = false) {
        const graphDiv = document.getElementById("task-graph");
        if (!graphDiv) return;
        if (typeof mermaid === "undefined") return;
        const definition = this.buildTaskGraphDefinition(cfg.TASK_GRAPH, allTaskStatus, isInterrupted);
        // The graph only changes when a task changes state: skip the redraw
        // (and its flicker) on polls that bring nothing new.
        if (definition === _taskGraphDefinition) return;
        _taskGraphDefinition = definition;
        try {
            _taskGraphRenderCount++;
            const { svg } = await mermaid.render(`task-graph-${_taskGraphRenderCount}`, definition);
            graphDiv.innerHTML = svg;
        } catch (e) {
            console.error("Mermaid render error:", e);
        }
    },

    buildTaskGraphDefinition(taskGraph, allTaskStatus, isInterrupted) {
        const lines = [
            "flowchart LR",
            // Four colours, shared with the timeline (task.css): white not
            // started, blue running, green success, red error. A skipped task
            // never ran, so it is white too, its border dashed.
            "    classDef none fill:#ffffff,stroke:#adb5bd,color:#495057",
            "    classDef queued fill:#ffffff,stroke:#adb5bd,color:#495057",
            "    classDef skipped fill:#ffffff,stroke:#adb5bd,color:#495057,stroke-dasharray:4 3",
            "    classDef running fill:#a5d8ff,stroke:#1c7ed6,color:#0b3d6e",
            "    classDef ready fill:#a5d8ff,stroke:#1c7ed6,color:#0b3d6e",
            "    classDef success fill:#b2f2bb,stroke:#2f9e44,color:#0b4a1a",
            "    classDef failed fill:#ffc9c9,stroke:#e03131,color:#6e0b0b",
            "    classDef retrying fill:#ffc9c9,stroke:#e03131,color:#6e0b0b",
        ];
        for (const node of taskGraph) {
            const label = node.name.replace(/"/g, "#quot;");
            const statusClass = this.getTaskGraphClass(allTaskStatus[node.name], isInterrupted);
            lines.push(`    t${node.id}["${label}"]:::${statusClass}`);
        }
        for (const node of taskGraph) {
            const nodeId = `t${node.id}`;
            for (const upstream of node.upstreams) {
                lines.push(`    t${upstream} --> ${nodeId}`);
            }
            for (const successor of node.successors) {
                lines.push(`    ${nodeId} -.->|then| t${successor}`);
            }
            for (const fallback of node.fallbacks) {
                lines.push(`    ${nodeId} -.->|on fail| t${fallback}`);
            }
            for (const check of node.readiness_checks) {
                lines.push(`    ${nodeId} -.->|ready?| t${check}`);
            }
        }
        return lines.join("\n");
    },

    getTaskGraphClass(taskStatus, isInterrupted) {
        if (!taskStatus || taskStatus.history.length === 0) return "none";
        const finalStatus = UTIL.getFinalTaskStatus(taskStatus);
        switch (finalStatus) {
            case "completed":
                return "success";
            case "skipped":
                return "skipped";
            case "failed":
                return "retrying";
            case "permanently-failed":
                return "failed";
            case "terminated":
                // The session terminates every task it never ran (a fallback
                // that wasn't needed, say): only a started one was cut short.
                return taskStatus.history.some(h => h.status === "started") ? "failed" : "none";
            case "started":
            case "ready":
                // An interrupted run left it mid-way: it never finished.
                if (isInterrupted) return "failed";
                return finalStatus === "ready" ? "ready" : "running";
            default:
                return "queued";
        }
    },

    buildGanttDefinition(allTaskStatus, isInterrupted) {
        const now = Date.now();
        const taskNames = Object.keys(allTaskStatus).filter(
            name => allTaskStatus[name].history.length > 0
        );
        if (taskNames.length === 0) return null;

        const lines = [
            "gantt",
            "    dateFormat x",
            "    axisFormat %H:%M:%S",
            "    section Tasks",
        ];

        for (const taskName of taskNames) {
            const taskStatus = allTaskStatus[taskName];
            const startTime = new Date(taskStatus.history[0].time).getTime();
            const endTime = Math.max(
                startTime + 1,
                this.getTaskEndDateTime(taskStatus, now, isInterrupted).getTime()
            );
            const finalStatus = UTIL.getFinalTaskStatus(taskStatus);
            // Mermaid's tags pick the bar's colour (task.css): done green,
            // crit red, active blue, none white.
            let mermaidStatus;
            if (finalStatus === "completed") {
                mermaidStatus = "done, ";
            } else if (finalStatus === "skipped") {
                mermaidStatus = "";
            } else if (finalStatus === "failed" || finalStatus === "permanently-failed") {
                mermaidStatus = "crit, ";
            } else if (finalStatus === "terminated") {
                // Only a task that started was cut short; one it never ran wasn't.
                const wasStarted = taskStatus.history.some(h => h.status === "started");
                mermaidStatus = wasStarted ? "crit, " : "";
            } else if (isInterrupted) {
                // The run stopped with this task mid-way: it is not running.
                mermaidStatus = "crit, ";
            } else {
                mermaidStatus = "active, ";
            }
            const safeLabel = taskName.replace(/[:#;,]/g, "-");
            lines.push(`    ${safeLabel} :${mermaidStatus}${startTime}, ${endTime}`);
        }

        return lines.join("\n");
    },

    getTaskEndDateTime(taskStatus, now, isInterrupted) {
        // An interrupted run's tasks stopped at their last record, not now.
        if (
            isInterrupted ||
            taskStatus.is_completed ||
            taskStatus.is_terminated ||
            taskStatus.is_skipped ||
            taskStatus.is_permanently_failed
        ) {
            const histories = taskStatus.history;
            if (histories.length > 0) {
                return new Date(histories[histories.length - 1].time);
            }
        }
        return new Date(now);
    },
};
