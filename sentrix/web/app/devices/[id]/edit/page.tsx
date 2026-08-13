'use client';

/**
 * Edit a camera's details.
 *
 * Only the fields the API actually accepts on update are offered. Identity,
 * capabilities and channel layout come from probing the hardware and are not
 * editable here — letting an installer hand-type "this camera supports PTZ"
 * would put a claim in the record that nothing verified.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useParams, useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import { ErrorNotice } from '@/components/installer/ErrorNotice';
import { api } from '@/lib/api';

export default function EditDevicePage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const qc = useQueryClient();

  const device = useQuery({ queryKey: ['device', id], queryFn: () => api.devices.get(id) });

  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [height, setHeight] = useState('');

  useEffect(() => {
    if (device.data) {
      setName(device.data.display_name);
      setNote(device.data.location_note ?? '');
    }
  }, [device.data]);

  const save = useMutation({
    mutationFn: () =>
      api.devices.update(id, {
        display_name: name.trim() || undefined,
        location_note: note.trim() || null,
        mount_height_m: height.trim() ? Number(height) : undefined,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['device', id] });
      qc.invalidateQueries({ queryKey: ['devices'] });
      router.push(`/devices/${id}`);
    },
  });

  if (device.isLoading) {
    return <main className="mx-auto max-w-2xl p-6"><div className="card h-48 animate-pulse" /></main>;
  }
  if (device.isError) {
    return (
      <main className="mx-auto max-w-2xl p-6">
        <ErrorNotice error={device.error} onRetry={() => device.refetch()} />
      </main>
    );
  }

  return (
    <main className="mx-auto max-w-2xl space-y-6 p-6">
      <header>
        <a className="text-xs text-fg-muted hover:text-fg-secondary" href={`/devices/${id}`}>
          ← Back to camera
        </a>
        <h1 className="mt-1 text-2xl font-semibold">Edit camera</h1>
      </header>

      <section className="card space-y-4 p-5">
        <label className="block">
          <span className="mb-1 block text-xs text-fg-muted">Name</span>
          <input
            className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 text-sm"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>

        <label className="block">
          <span className="mb-1 block text-xs text-fg-muted">
            Where it is (helps whoever attends a fault)
          </span>
          <textarea
            className="w-full rounded-md border border-white/10 bg-bg-overlay p-3 text-sm"
            rows={3}
            placeholder="e.g. Above the main shutter, facing the road"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </label>

        <label className="block">
          <span className="mb-1 block text-xs text-fg-muted">
            Mounting height in metres (optional)
          </span>
          <input
            className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 text-sm"
            inputMode="decimal"
            placeholder="3.5"
            value={height}
            onChange={(e) => setHeight(e.target.value.replace(/[^\d.]/g, ''))}
          />
        </label>

        <p className="text-xs text-fg-muted">
          Brand, model and capabilities are detected from the camera itself and cannot be
          edited by hand.
        </p>

        {save.isError && <ErrorNotice error={save.error} />}

        <div className="flex gap-2">
          <button className="btn-primary" disabled={save.isPending} onClick={() => save.mutate()}>
            {save.isPending ? 'Saving…' : 'Save'}
          </button>
          <button className="btn-ghost" onClick={() => router.push(`/devices/${id}`)}>
            Cancel
          </button>
        </div>
      </section>
    </main>
  );
}
