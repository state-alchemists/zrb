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
                await this.showTaskGraph(data.task_status);
                await this.showCurrentSession(data.task_status, data.finished);
                if (data.finished) {
                    isFinished = true;
                } else {
                    await UTIL.delay(200);
                }
            } catch (error) {
                console.error("Error fetching session status:", error);
                errorCount++;
                if (errorCount > 5) {
                    console.error("Exceeding maximum error count, quitting");
                    return;
                }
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

    async showCurrentSession(allTaskStatus, finished) {
        const ganttDiv = document.getElementById("history-gantt");
        if (!ganttDiv) return;
        if (typeof mermaid === "undefined") return;
        const definition = this.buildGanttDefinition(allTaskStatus, finished);
        if (!definition) return;
        try {
            _ganttRenderCount++;
            const { svg } = await mermaid.render(`gantt-${_ganttRenderCount}`, definition);
            ganttDiv.innerHTML = svg;
        } catch (e) {
            console.error("Mermaid render error:", e);
        }
    },

    async showTaskGraph(allTaskStatus) {
        const graphDiv = document.getElementById("task-graph");
        if (!graphDiv) return;
        if (typeof mermaid === "undefined") return;
        const definition = this.buildTaskGraphDefinition(cfg.TASK_GRAPH, allTaskStatus);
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

    buildTaskGraphDefinition(taskGraph, allTaskStatus) {
        const nodeIds = {};
        taskGraph.forEach((node, index) => { nodeIds[node.name] = `t${index}`; });
        const lines = [
            "flowchart LR",
            "    classDef none fill:#ffffff,stroke:#adb5bd,color:#495057",
            "    classDef queued fill:#e9ecef,stroke:#868e96,color:#343a40",
            "    classDef running fill:#a5d8ff,stroke:#1c7ed6,color:#0b3d6e",
            "    classDef ready fill:#96f2d7,stroke:#0ca678,color:#08473a",
            "    classDef success fill:#b2f2bb,stroke:#2f9e44,color:#0b4a1a",
            "    classDef skipped fill:#fcc2d7,stroke:#d6336c,color:#5c1130",
            "    classDef failed fill:#ffc9c9,stroke:#e03131,color:#6e0b0b",
            "    classDef retrying fill:#ffec99,stroke:#f08c00,color:#5c3800",
        ];
        for (const node of taskGraph) {
            const label = node.name.replace(/"/g, "#quot;");
            const statusClass = this.getTaskGraphClass(allTaskStatus[node.name]);
            lines.push(`    ${nodeIds[node.name]}["${label}"]:::${statusClass}`);
        }
        for (const node of taskGraph) {
            const nodeId = nodeIds[node.name];
            for (const upstream of node.upstreams) {
                lines.push(`    ${nodeIds[upstream]} --> ${nodeId}`);
            }
            for (const successor of node.successors) {
                lines.push(`    ${nodeId} -.->|then| ${nodeIds[successor]}`);
            }
            for (const fallback of node.fallbacks) {
                lines.push(`    ${nodeId} -.->|on fail| ${nodeIds[fallback]}`);
            }
            for (const check of node.readiness_checks) {
                lines.push(`    ${nodeId} -.->|ready?| ${nodeIds[check]}`);
            }
        }
        return lines.join("\n");
    },

    getTaskGraphClass(taskStatus) {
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
                return "running";
            case "ready":
                return "ready";
            default:
                return "queued";
        }
    },

    buildGanttDefinition(allTaskStatus, finished) {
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
                this.getTaskEndDateTime(taskStatus, now).getTime()
            );
            const finalStatus = UTIL.getFinalTaskStatus(taskStatus);
            let mermaidStatus;
            if (finalStatus === "completed" || finalStatus === "skipped") {
                mermaidStatus = "done, ";
            } else if (finalStatus === "failed" || finalStatus === "permanently-failed") {
                mermaidStatus = "crit, ";
            } else {
                mermaidStatus = "active, ";
            }
            const safeLabel = taskName.replace(/[:#;,]/g, "-");
            lines.push(`    ${safeLabel} :${mermaidStatus}${startTime}, ${endTime}`);
        }

        return lines.join("\n");
    },

    getTaskEndDateTime(taskStatus, now) {
        if (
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
