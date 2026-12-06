import { memo, useMemo, useState } from "react";
import ReactFlow, {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  type Edge,
  type Node,
  type NodeProps,
} from "reactflow";
import { api } from "../api/client";
import type { Memory } from "../api/types";
import { DetailPanel } from "./MemoryExplorer";
import { EmptyState, ErrorBanner, LoadingRow, SectionCard, Spinner } from "../components/ui";
import { IconRefresh } from "../components/icons";
import { useAsync } from "../lib/hooks";
import { layoutGraph } from "../lib/graphLayout";
import { cn } from "../lib/cn";

const EDGE_STYLES: Record<string, { stroke: string; dashed?: boolean; label: string }> = {
  SUPERSEDED_BY: { stroke: "#8b5cf6", dashed: true, label: "superseded by" },
  CONTRADICTS: { stroke: "#f43f5e", dashed: true, label: "contradicts" },
  SUPPORTED_BY: { stroke: "#10b981", label: "supported by" },
  HAS_ATTRIBUTE: { stroke: "#0ea5e9", label: "has attribute" },
  BELONGS_TO: { stroke: "#64748b", label: "belongs to" },
  DEPENDS_ON: { stroke: "#f59e0b", dashed: true, label: "depends on" },
  DERIVED_FROM: { stroke: "#14b8a6", dashed: true, label: "derived from" },
};

const NODE_TONE: Record<string, string> = {
  Entity: "border-sky-300/80 bg-sky-50 dark:border-sky-500/40 dark:bg-sky-500/10",
  Attribute: "border-line bg-raised",
  Memory: "border-line bg-surface",
};

interface MeshNodeData {
  label: string;
  type: string;
  graphLabel?: string;
  memory?: Memory;
  selected: boolean;
}

const MeshNode = memo(({ data, selected }: NodeProps<MeshNodeData>) => {
  const m = data.memory;
  return (
    <div
      className={cn(
        "min-w-[110px] max-w-[230px] rounded-md border px-2.5 py-1.5 text-left shadow-card transition",
        NODE_TONE[data.type] ?? "border-line bg-surface",
        selected && "ring-2 ring-accent/60",
      )}
    >
      <Handle type="target" position={Position.Top} />
      <div className="flex items-center gap-1.5">
        <span
          className={cn(
            "h-1.5 w-1.5 shrink-0 rounded-full",
            data.type === "Entity"
              ? "bg-sky-500"
              : data.type === "Attribute"
                ? "bg-slate-400"
                : m?.status === "active"
                  ? "bg-emerald-500"
                  : m?.status === "pending_review"
                    ? "bg-amber-500"
                    : m?.status === "rejected"
                      ? "bg-rose-500"
                      : "bg-slate-400",
          )}
        />
        <span className="truncate text-xs font-medium">{data.label}</span>
      </div>
      {data.type === "Memory" && (
        <div className="mt-0.5 truncate text-2xs text-muted">
          {m ? `${m.attribute}: ${m.value}` : (data.graphLabel ?? "memory")}
        </div>
      )}
      {data.type !== "Memory" && data.graphLabel && data.graphLabel !== data.label && (
        <div className="mt-0.5 truncate text-2xs text-faint">{data.graphLabel}</div>
      )}
      <Handle type="source" position={Position.Bottom} />
    </div>
  );
});
MeshNode.displayName = "MeshNode";

const nodeTypes = { mesh: MeshNode };

const EDGE_TYPES = Object.keys(EDGE_STYLES);

export default function MemoryGraph() {
  const [limit, setLimit] = useState(300);
  const [edgeType, setEdgeType] = useState("");
  const [nonce, setNonce] = useState(0);
  const [focus, setFocus] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);

  const graph = useAsync(
    () => api.graph({ limit, edge_type: edgeType || undefined }),
    [limit, edgeType, nonce],
  );

  const { nodes, edges } = useMemo(() => {
    const payload = graph.data;
    if (!payload || payload.nodes.length === 0) {
      return { nodes: [] as Node[], edges: [] as Edge[] };
    }
    const positioned = layoutGraph(payload.nodes, payload.edges, {
      width: Math.max(1100, payload.nodes.length * 42),
      height: 780,
    });
    const flowNodes: Node<MeshNodeData>[] = positioned.map((n) => ({
      id: n.id,
      type: "mesh",
      position: { x: n.x, y: n.y },
      data: {
        label: n.properties?.graph_label
          ? String(n.properties.graph_label)
          : n.label.replace(/_/g, " "),
        type: n.type,
        graphLabel: n.properties?.graph_label ? String(n.properties.graph_label) : undefined,
        memory: undefined,
        selected: false,
      },
    }));
    const flowEdges: Edge[] = payload.edges.map((e) => {
      const style = EDGE_STYLES[e.type] ?? { stroke: "var(--c-line-strong)", label: e.type };
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        label: style.label,
        animated: false,
        style: {
          stroke: style.stroke,
          strokeWidth: selectedEdge === e.id ? 2.4 : 1.3,
          strokeDasharray: style.dashed ? "5 4" : undefined,
        },
        labelStyle: { fontSize: 9, fill: "var(--c-muted)" },
        labelBgStyle: { fill: "var(--c-bg)", fillOpacity: 0.85 },
        labelBgPadding: [3, 2] as [number, number],
        labelBgBorderRadius: 3,
        markerEnd: { type: MarkerType.ArrowClosed, color: style.stroke, width: 14, height: 14 },
      };
    });
    return { nodes: flowNodes, edges: flowEdges };
  }, [graph.data, selectedEdge]);

  const counts = graph.data
    ? {
        nodes: graph.data.nodes.length,
        edges: graph.data.edges.length,
        memories: graph.data.nodes.filter((n) => n.type === "Memory").length,
        entities: graph.data.nodes.filter((n) => n.type === "Entity").length,
      }
    : null;

  return (
    <div className="space-y-4">
      <SectionCard
        title="Graph controls"
        subtitle="Entities, attributes and memory relationships rendered from /api/graph"
        actions={
          <button className="btn-ghost text-xs" onClick={() => setNonce((n) => n + 1)}>
            <IconRefresh size={13} /> Reload
          </button>
        }
      >
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-xs">
            <span className="label">Relationship filter</span>
            <select
              className="field mt-1.5 w-48"
              value={edgeType}
              onChange={(e) => setEdgeType(e.target.value)}
            >
              <option value="">All relationships</option>
              {EDGE_TYPES.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            <span className="label">Max edges</span>
            <select
              className="field mt-1.5 w-32"
              value={limit}
              onChange={(e) => setLimit(Number(e.target.value))}
            >
              {[100, 200, 300, 500, 1000, 2000].map((v) => (
                <option key={v} value={v}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <div className="flex flex-wrap gap-1.5 pb-1">
            {Object.entries(EDGE_STYLES).map(([type, s]) => (
              <span
                key={type}
                className={cn(
                  "chip border-line bg-raised text-muted",
                  edgeType && edgeType !== type && "opacity-40",
                )}
              >
                <span className="h-0.5 w-3 rounded" style={{ background: s.stroke }} />
                {type.toLowerCase().replace(/_/g, " ")}
              </span>
            ))}
          </div>
          {counts && (
            <div className="ml-auto pb-1 text-2xs text-muted">
              {counts.entities} entities · {counts.memories} memories · {counts.edges} edges
            </div>
          )}
        </div>
      </SectionCard>

      <div className="card relative h-[calc(100vh-330px)] min-h-[460px] overflow-hidden">
        {graph.loading && !graph.data ? (
          <LoadingRow text="Building graph…" />
        ) : graph.error ? (
          <div className="p-4">
            <ErrorBanner message={graph.error} onRetry={graph.reload} />
          </div>
        ) : nodes.length === 0 ? (
          <EmptyState
            title="No graph data yet"
            hint="The graph is populated as memories are created, superseded or contradicted. Add a memory to see entities and relationships appear."
          />
        ) : (
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            onNodeClick={(_, node) => {
              if (node.id.startsWith("mem_")) setFocus(node.id);
            }}
            onEdgeClick={(_, edge) => setSelectedEdge(edge.id)}
            onPaneClick={() => setSelectedEdge(null)}
            fitView
            fitViewOptions={{ padding: 0.18 }}
            minZoom={0.12}
            maxZoom={2.2}
            proOptions={{ hideAttribution: true }}
            nodesConnectable={false}
            elementsSelectable
          >
            <Background gap={22} size={1} color="var(--c-line)" />
            <Controls showInteractive={false} />
            <MiniMap
              pannable
              zoomable
              nodeColor={(n) =>
                (n.data as MeshNodeData)?.type === "Entity"
                  ? "#0ea5e9"
                  : (n.data as MeshNodeData)?.type === "Attribute"
                    ? "#94a3b8"
                    : "var(--c-accent)"
              }
              maskColor="color-mix(in srgb, var(--c-bg) 78%, transparent)"
              style={{ background: "var(--c-surface)", border: "1px solid var(--c-line)" }}
            />
          </ReactFlow>
        )}

        {graph.loading && graph.data && (
          <div className="absolute right-3 top-3 flex items-center gap-2 rounded-full border border-line bg-surface px-2.5 py-1 text-2xs text-muted shadow-card">
            <Spinner className="h-3 w-3" /> refreshing
          </div>
        )}

        <div className="pointer-events-none absolute bottom-3 left-3 rounded-md border border-line bg-surface/90 px-2.5 py-1.5 text-2xs text-muted backdrop-blur">
          Click a memory node to inspect it · scroll to zoom · drag to pan
        </div>
      </div>

      {focus && <DetailPanel id={focus} onClose={() => setFocus(null)} onNavigate={setFocus} />}
    </div>
  );
}
