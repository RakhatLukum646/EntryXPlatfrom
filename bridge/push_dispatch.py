"""A sleeping delivery worker, woken by a committed record or an explicit test."""
from __future__ import annotations

import json
import logging
import threading

log = logging.getLogger('entryx.push')


class ExpiredToken(Exception):
    pass


class PushService:
    def __init__(self, store, source, sender=None, realtime=None):
        self.store, self.source, self.sender = store, source, sender
        self.realtime = realtime
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread = None
        self.advances = None
        self.flush_discussions = None
        self.flush_payments = None
        self.discussion_allowed = lambda login, payload: False
        self.advance_eligible = lambda login, agent: False

    def wake(self):
        self.wake_event.set()

    def tick(self):
        if self.sender is None and self.realtime is None:
            return
        if self.flush_discussions:
            self.flush_discussions()
        if self.flush_payments and self.sender is not None:
            self.flush_payments()
        if self.advances is not None and self.sender is not None:
            while not self.stop_event.is_set():
                notices = self.advances.pending_notices()
                if not notices:
                    break
                for notice in notices:
                    self.store.queue_advance(notice, self.advance_eligible)
                    self.advances.acknowledge_notice(notice['id'])
        while not self.stop_event.is_set():
            events = self.source.pending()
            if not events:
                break
            for event in events:
                recipients = self.source.recipients(event)
                foreground = self.realtime.publish(event, recipients) if self.realtime else set()
                self.store.queue_event(event, recipients, foreground=foreground)
                if foreground:
                    log.info('Notification acknowledged via WebSocket event=%s devices=%d', event['id'], len(foreground))
                self.source.acknowledge(event['id'])
        while not self.stop_event.is_set():
            job = self.store.claim()
            if job is None:
                break
            payload = json.loads(job['payload'])
            if payload['kind'] == 'discussion' and not self.discussion_allowed(job['login'], payload):
                self.store.delivered(job)
                continue
            if payload['kind'] == 'advance' and not self.advance_eligible(job['login'], job['agent']):
                self.store.delivered(job)
                continue
            if self.realtime and self.realtime.offer(job):
                self.store.delivered(job)
                log.info('Notification acknowledged via WebSocket event=%s agent=%s', job['event_key'], job['agent'])
                continue
            try:
                if self.sender is None:
                    raise RuntimeError('Firebase sender unavailable')
                self.sender.send(job['token'], payload)
            except ExpiredToken:
                self.store.remove(job['device_id'], job['token'])
            except Exception as exc:
                self.store.retry(job)
                log.warning('FCM delivery deferred event=%s (%s)', job['event_key'], type(exc).__name__)
            else:
                self.store.delivered(job)
                log.info('Push accepted by FCM event=%s agent=%s', job['event_key'], job['agent'])

    def start(self):
        if (self.sender is None and self.realtime is None) or self.thread is not None:
            return
        def run():
            while not self.stop_event.is_set():
                self.wake_event.clear()
                try:
                    self.tick()
                    delay = self.store.next_delay()
                except Exception as exc:
                    log.warning('Push event processing deferred (%s)', type(exc).__name__)
                    delay = 60
                # No timeout when idle. A timer is used only for an already failed/leased job.
                self.wake_event.wait(delay)
        self.thread = threading.Thread(target=run, name='entryx-web-push', daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.wake()
        if self.thread is not None:
            self.thread.join(timeout=2)
