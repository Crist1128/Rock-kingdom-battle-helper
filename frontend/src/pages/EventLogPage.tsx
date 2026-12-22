import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useAppStore } from "@/store/useAppStore";
import { EventTimeline } from "@/components/EventTimeline";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { api } from "@/lib/api";

export function EventLogPage() {
  const queryClient = useQueryClient();
  const { currentBattleId, setCurrentBattleId } = useAppStore();
  const [battleIdInput, setBattleIdInput] = useState(currentBattleId ?? "");
  const [eventIdInput, setEventIdInput] = useState("");
  const eventEditor = useRef<HTMLInputElement>(null);
  const [correctionTurn, setCorrectionTurn] = useState(1);
  const [correctionType, setCorrectionType] = useState("manual_correction");
  const [correctionNotes, setCorrectionNotes] = useState("");
  const [lastMessage, setLastMessage] = useState<string | null>(null);
  const refreshTimeline = () => queryClient.invalidateQueries({ queryKey: ["timeline", currentBattleId] });
  const voidMutation = useMutation({
    mutationFn: () => api.battles.voidEvent(currentBattleId!, eventIdInput.trim(), { reason: "manual_void" }),
    onSuccess: () => {
      refreshTimeline();
      setLastMessage("事件已作废；时间线刷新后将不再显示原事件。");
    },
  });
  const correctMutation = useMutation({
    mutationFn: () => api.battles.correctEvent(currentBattleId!, eventIdInput.trim(), {
      replacement_event: {
        turn_number: correctionTurn,
        event_type: correctionType,
        source: "manual_input",
        manual_override: true,
        notes: correctionNotes,
      },
      reason: correctionNotes || "manual_correct",
      void_original: true,
    }),
    onSuccess: (event) => {
      refreshTimeline();
      setLastMessage(`已创建修正事件：${event.event_id}`);
    },
  });
  return (
    <div className="space-y-6">
      <div>
          <h1 className="text-2xl font-bold">事件日志</h1>
          <p className="mt-1 text-muted-foreground">查看时间线，并使用后端提供的事件作废与基础修正接口。</p>
      </div>
      <Card>
        <CardContent className="flex items-end gap-3 pt-5">
          <label className="min-w-0 flex-1 text-sm font-medium">战斗 ID<Input value={battleIdInput} onChange={(e) => setBattleIdInput(e.target.value)} /></label>
          <Button disabled={!battleIdInput.trim() || battleIdInput.trim() === currentBattleId || voidMutation.isPending || correctMutation.isPending}
            onClick={() => {
              setCurrentBattleId(battleIdInput.trim());
              setEventIdInput("");
              setCorrectionTurn(1);
              setCorrectionType("manual_correction");
              setCorrectionNotes("");
              setLastMessage(null);
            }}>切换</Button>
        </CardContent>
      </Card>
      <div className="event-columns grid grid-cols-1 items-start gap-6 [overflow-wrap:anywhere]">
        <EventTimeline
          key={currentBattleId}
          battleId={currentBattleId}
          selectedEventId={eventIdInput}
          onSelectEvent={(eventId) => {
            setEventIdInput(eventId);
            setLastMessage(null);
            eventEditor.current?.scrollIntoView({ block: "nearest" });
          }}
        />
        <Card>
          <CardHeader>
            <CardTitle>事件纠错</CardTitle>
            <CardDescription>从时间线选择事件后，可在这里作废或修正。</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            <label className="block text-sm font-medium">事件 ID
              <Input ref={eventEditor} className="scroll-mt-44 scroll-mb-28" value={eventIdInput}
                onChange={(e) => setEventIdInput(e.target.value)} placeholder="选择事件或输入事件 ID" />
            </label>
            <Button className="w-full" variant="destructive" disabled={!currentBattleId || !eventIdInput.trim() || voidMutation.isPending} onClick={() => voidMutation.mutate()}>作废事件</Button>
            <div className="rounded-2xl border bg-raised/60 p-3">
              <div className="mb-2 flex items-center gap-2">
                <Badge variant="outline">通用修正</Badge>
                <span className="text-xs text-muted-foreground">创建替代事件并作废原事件</span>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="text-sm font-medium">回合</label>
                  <Input type="number" value={correctionTurn} onChange={(e) => setCorrectionTurn(Number(e.target.value))} />
                </div>
                <div>
                  <label className="text-sm font-medium">事件类型</label>
                  <Input value={correctionType} onChange={(e) => setCorrectionType(e.target.value)} />
                </div>
              </div>
              <div className="mt-2">
                <label className="text-sm font-medium">修正说明</label>
                <Input value={correctionNotes} onChange={(e) => setCorrectionNotes(e.target.value)} placeholder="例如：原识别有误，改为手动修正事件" />
              </div>
              <Button className="mt-3 w-full" variant="secondary" disabled={!currentBattleId || !eventIdInput.trim() || correctMutation.isPending} onClick={() => correctMutation.mutate()}>
                {correctMutation.isPending ? "修正中..." : "创建修正事件"}
              </Button>
            </div>
            <div className="rounded-2xl border bg-raised/60 p-3"><Badge variant="secondary">暂缓</Badge><div className="mt-2">事件重放与复杂修正暂时不作为当前主流程功能展示。</div></div>
            {lastMessage ? <div className="rounded-2xl border bg-success/10 p-3 text-success">{lastMessage}</div> : null}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
