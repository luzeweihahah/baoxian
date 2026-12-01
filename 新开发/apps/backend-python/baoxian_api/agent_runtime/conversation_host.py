"""Read and resume the pinned Hermes native transcript for the insurance service."""

import logging

from .hermes_host import run_hermes


_LOG = logging.getLogger(__name__)


def prepare_conversation_home(home):
    home.mkdir(parents=True, exist_ok=True)
    try:
        with (home / 'config.yaml').open('x', encoding='utf-8') as config:
            config.write(
                "tools:\n  tool_search:\n    enabled: 'off'\n"
                "auxiliary:\n  title_generation:\n    enabled: false\n"
            )
    except FileExistsError:
        pass


def conversation_runner(load_config, home):
    def run(message, instructions, conversation_id, turn_id, checkpoint, tools):
        from persistence_assembly import open_persistence, profile_scope
        from persistence.conversation.messages import ConversationRequest, NewMessage, ReplaceMode

        session_id = f'insurance-{conversation_id}'
        config = load_config()
        config['skip_background_review'] = True
        # The API supplies its own store and identity for every turn.
        for key in ('session_db', 'persistence', 'session_id', 'parent_session_id'):
            config.pop(key, None)

        with open_persistence(profile_scope(home=home), eager=True) as store:
            raw = ConversationRequest(include_row_ids=True)
            replay = ConversationRequest(repair_alternation=True, include_row_ids=True)
            session = store.sessions.get(session_id)
            if session is None and checkpoint:
                raise RuntimeError('Hermes session is missing for a completed turn')
            if session is not None:
                current = store.messages.read_conversation(session_id, raw)
                prefix = [row for row in current if row.row_id <= checkpoint]
                if checkpoint and (not prefix or prefix[-1].row_id != checkpoint):
                    raise RuntimeError('Hermes transcript no longer contains the completed turn checkpoint')
                if len(prefix) != len(current):
                    # Ignore the unfinished suffix after a crash or provider failure. The kept rows
                    # retain their original IDs under ARCHIVE_DROPPED.
                    store.messages.replace_transcript(
                        session_id, [NewMessage.from_live(row.as_openai_message()) for row in prefix],
                        ReplaceMode.ARCHIVE_DROPPED,
                    )
                if session.ended_at is not None:
                    store.sessions.reopen(session_id)
                history = [row.as_openai_message() for row in store.messages.read_conversation(session_id, replay)]
            else:
                history = []

            report = run_hermes(message, instructions, config, turn_id, tools,
                                session=(store, session_id), conversation_history=history)
            answer = report['turn'].get('final_response')
            if report['status'] != 'completed' or not answer or report['cleanup']['agent_closed'] is not True:
                _LOG.warning('Hermes 未完成回合 %s (%s)', turn_id, report['turn'].get('turn_exit_reason', report['status']))
                return {'status': report['status'] if report['status'] != 'completed' else 'failed'}
            rows = store.messages.read_conversation(session_id, raw)
            if not rows or rows[-1].row_id <= checkpoint or rows[-1].role != 'assistant':
                raise RuntimeError('Hermes did not persist the completed turn')
            return dict(status='completed', answer=answer, checkpoint=rows[-1].row_id)

    return run
