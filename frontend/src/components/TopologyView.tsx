import { Background, Controls, MarkerType, MiniMap, Position, ReactFlow } from '@xyflow/react'
import type { Edge as FlowEdge, Node } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { targetStatus, type Service, type TargetHealth, type TopologyEdge } from '../types'
import { Status } from './UI'

const KNOWN_POSITIONS: Record<string, { x: number; y: number }> = {
  'api-gateway': { x: 24, y: 120 },
  'order-service': { x: 270, y: 36 },
  'user-service': { x: 320, y: 214 },
  postgres: { x: 600, y: 36 },
  redis: { x: 600, y: 214 },
}

export default function TopologyView({
  services,
  edges,
  targets, highlighted=[],
}: {
  services: Service[]
  edges: TopologyEdge[]
  targets: TargetHealth[]
  highlighted?: string[]
}) {
  const columnOffsets = [240, 340, 340]
  const nodes: Node[] = services.map((service) => {
    const column = service.service_type === 'gateway' ? 0 : service.service_type === 'api' ? 1 : 2
    const position = KNOWN_POSITIONS[service.name] ?? {
      x: column * 270 + 24,
      y: columnOffsets[column],
    }
    if (!KNOWN_POSITIONS[service.name]) {
      columnOffsets[column] += 130
    }
    const health = targetStatus(service, targets)
    return {
      id: service.id,
      position,
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
      className: `${highlighted.includes(service.id)?"marked":""} service-node health-${health.toLowerCase()}`,
      ariaLabel: service.name,
      data: {
        label: (
          <a href={`/services/${service.id}`} title={`${service.display_name || service.name} · ${service.service_type}`}>
            <span className="node-top">
              <span className="node-name">{service.name}</span>
              <span className="node-kind">{service.service_type}</span>
            </span>
            <small><Status state={health} /></small>
          </a>
        ),
      },
    }
  })

  const connections: FlowEdge[] = edges.map((edge) => {
    const color = edge.is_critical ? '#fbbf24' : '#6e8bb5'
    return {
      id: `${edge.source_service_id}-${edge.target_service_id}`,
      source: edge.source_service_id,
      target: edge.target_service_id,
      label: edge.dependency_type,
      ariaLabel: `${edge.is_critical ? 'Critical ' : ''}${edge.dependency_type} dependency`,
      markerEnd: { type: MarkerType.ArrowClosed, color },
      style: { stroke: color, strokeWidth: edge.is_critical ? 2.5 : 1.6 },
      labelStyle: { fill: '#e8eef8', fontSize: 11, fontWeight: 600 },
      labelBgStyle: { fill: '#111723', fillOpacity: 0.94, stroke: '#2c394f', strokeWidth: 1 },
      labelBgPadding: [7, 3],
      labelBgBorderRadius: 5,
    }
  })

  return (
    <div className="dependency-graph" role="region" aria-label="Service topology">
      <ReactFlow
        nodes={nodes}
        edges={connections}
        colorMode="dark"
        fitView
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        deleteKeyCode={null}
      >
        <Background gap={22} size={1} color="#1e2736" />
        <MiniMap
          pannable
          zoomable
          nodeColor={(node) =>
            node.className?.includes('health-up')
              ? '#34d399'
              : node.className?.includes('health-down')
                ? '#fb7185'
                : '#64748b'
          }
          maskColor="rgba(7, 10, 16, 0.72)"
        />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  )
}
