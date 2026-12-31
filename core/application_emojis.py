import asyncio
import os

import discord

MAPPINGS = {'1547018483940982844': {'diag_backup': 1577663771319472209,
                         'diag_bug': 1577663773035200652,
                         'diag_latency': 1577663774503079958,
                         'diag_server': 1577660852247470241,
                         'diag_uptime': 1577663776499433605,
                         'lastfm_brand': 1587126186067361813,
                         'lastfm_loved': 1577663778244534302,
                         'lastfm_scrobble': 1577663779943092274,
                         'lastfm_top': 1577663781343993998,
                         'mod_ban': 1577663783310983180,
                         'mod_kick': 1577663785328582668,
                         'mod_lock': 1577663787069341810,
                         'mod_timeout': 1577663789233479863,
                         'mod_unlock': 1577663791154466888,
                         'mod_warn': 1577663792660348981,
                         'giveaway_gift': 1587430429567483974,
                         'staff_hammer': 1587430442791870557,
                         'music_lyrics': 1587430431651930183,
                         'music_sync': 1588147314583937247,
                         'statsfm_logo': 1587430444322918402,
                         'music_repeat_on': 1587430434462109848,
                         'music_repeat_one': 1587430435737051229,
                         'music_pause': 1577663794715566230,
                         'music_play': 1577663796678361109,
                         'music_queue': 1577663798280724582,
                         'music_repeat': 1577663799639543860,
                         'music_shuffle': 1577663801464066138,
                         'music_skip': 1577663803552702465,
                         'music_volume': 1577663805595586660,
                         'recovery_restore': 1577663807369642164,
                         'reply_error': 1577663809026396191,
                         'reply_help': 1577663810670698559,
                         'reply_info': 1577663813803581532,
                         'reply_loading': 1577663815720370238,
                         'reply_success': 1577663817733636106,
                         'security_panic': 1577663819210293310,
                         'starboard_featured': 1577663820887892118,
                         'starboard_pin': 1577663822309625989,
                         'starboard_star': 1577663824381739019,
                         'ticket_open': 1577663826177036369,
                         'voice_block': 1580695040445915166,
                         'voice_claim': 1580695042127962443,
                         'voice_hide': 1580695044090888192,
                         'voice_limit': 1580695054606016592,
                         'voice_permit': 1580695056031948830,
                         'voice_rename': 1580695057168859227,
                         'voice_reveal': 1580695058590597257,
                         'voice_room': 1580695060486557779,
                         'voice_transfer': 1580695064718610462,
                         'app_instagram': 1587110961020407890,
                         'app_tiktok': 1587110962484351078,
                         'app_x': 1587159111160692751,
                         'app_soundcloud': 1587312780011245568,
                         'app_youtube': 1587312781693034709,
                         'log_role_add': 1587259068752470198,
                         'log_role_remove': 1587259074502987806,
                         'log_role_edit': 1587259081792692364,
                         'log_channel_add': 1587259087333228556,
                         'log_channel_remove': 1587259092941021266,
                         'log_channel_edit': 1587259099278475386,
                         'log_member_edit': 1587259109353332786,
                         'log_member_join': 1587259115619623007,
                         'log_member_leave': 1587259121667670160,
                         'log_message_remove': 1587259127292362885,
                         'log_message_edit': 1587259133743075348,
                         'log_message_clear': 1587259139506315436,
                         'log_busy': 1587259146900734014,
                         'log_by': 1587259152374308929,
                         'log_note': 1587259158325895228,
                         'log_plus': 1587259164084936925,
                         'log_minus': 1587259169432543345,
                         'backup_box': 1587259175279530115,
                         'step_done': 1587259180761227419,
                         'step_now': 1587259186801287408,
                         'step_wait': 1587259192216002706,
                         'step_stop': 1587259198008328408,
                         'bar_left_full': 1587259204169891900,
                         'bar_left_empty': 1587259209857368105,
                         'bar_mid_full': 1587259215435665438,
                         'bar_mid_empty': 1587259220762431740,
                         'bar_right_full': 1587259228177830074,
                         'bar_right_empty': 1587259234045927485,
                         'bar_left_at1': 1587723745462583307,
                         'bar_left_at2': 1587723747203358720,
                         'bar_left_at3': 1587723748759576729,
                         'bar_mid_at1': 1587723750458130564,
                         'bar_mid_at2': 1587723751833870488,
                         'bar_mid_at3': 1587723752722927629,
                         'bar_right_at1': 1587723754648371240,
                         'bar_right_at2': 1587723755998945402,
                         'bar_right_at3': 1587723757336797227,
                         'shazam_loading': 1587723758527979664},
 '1575483811410616351': {'diag_backup': 1577663426963050611,
                         'diag_bug': 1577663428779311188,
                         'diag_latency': 1577663431132184616,
                         'diag_server': 1577660341775769683,
                         'diag_uptime': 1577663432746860624,
                         'lastfm_brand': 1587126176651018331,
                         'lastfm_loved': 1577663434290626581,
                         'lastfm_scrobble': 1577663435905310815,
                         'lastfm_top': 1577663437964714144,
                         'mod_ban': 1577663439646621697,
                         'mod_kick': 1577663443979206758,
                         'mod_lock': 1577663445631766639,
                         'mod_timeout': 1577663447091384451,
                         'mod_unlock': 1577663448731484221,
                         'mod_warn': 1577663450505547950,
                         'giveaway_gift': 1587394196912734273,
                         'staff_hammer': 1587402409397719152,
                         'music_lyrics': 1587391998698983504,
                         'music_sync': 1588147301346447372,
                         'statsfm_logo': 1587422376595955772,
                         'music_repeat_on': 1587392000406200472,
                         'music_repeat_one': 1587392001890979894,
                         'music_pause': 1577663452858818691,
                         'music_play': 1577663454981001257,
                         'music_queue': 1577663457057185932,
                         'music_repeat': 1577663459305332821,
                         'music_shuffle': 1577663461083713668,
                         'music_skip': 1577663462803378378,
                         'music_volume': 1577663464472711229,
                         'recovery_restore': 1577663466141909133,
                         'reply_error': 1577663467739938857,
                         'reply_help': 1577663469480583311,
                         'reply_info': 1577663471397634048,
                         'reply_loading': 1577663472991477831,
                         'reply_success': 1577663474799214594,
                         'security_panic': 1577663477055750147,
                         'starboard_featured': 1577663479018688575,
                         'starboard_pin': 1577663480935354419,
                         'starboard_star': 1577663482818601131,
                         'ticket_open': 1577663484613890171,
                         'voice_block': 1580653886962667702,
                         'voice_claim': 1580653892348158236,
                         'voice_hide': 1580653898010730609,
                         'voice_limit': 1580653904042008617,
                         'voice_permit': 1580653909968560150,
                         'voice_rename': 1580653915844649021,
                         'voice_reveal': 1580653921716932719,
                         'voice_room': 1580653927588823090,
                         'voice_transfer': 1580653933494538431,
                         'app_instagram': 1587109356074438687,
                         'app_tiktok': 1587109357752164513,
                         'app_x': 1587159100402171945,
                         'app_soundcloud': 1587305774219005953,
                         'app_youtube': 1587305776060436502,
                         'log_role_add': 1587258882487619635,
                         'log_role_remove': 1587258888540000477,
                         'log_role_edit': 1587258894588182775,
                         'log_channel_add': 1587258901907243161,
                         'log_channel_remove': 1587258907758301324,
                         'log_channel_edit': 1587258913529794741,
                         'log_member_edit': 1587258919183589458,
                         'log_member_join': 1587258924917067940,
                         'log_member_leave': 1587258931254665257,
                         'log_message_remove': 1587258937105981441,
                         'log_message_edit': 1587258943023878326,
                         'log_message_clear': 1587258950523420712,
                         'log_busy': 1587258957334839346,
                         'log_by': 1587258963110531343,
                         'log_note': 1587258968730898612,
                         'log_plus': 1587258974816702648,
                         'log_minus': 1587258980990849278,
                         'backup_box': 1587258987013734430,
                         'step_done': 1587258992772653066,
                         'step_now': 1587258998653198416,
                         'step_wait': 1587259005078868079,
                         'step_stop': 1587259012578152488,
                         'bar_left_full': 1587259019620253787,
                         'bar_left_empty': 1587259025387561002,
                         'bar_mid_full': 1587259031553319023,
                         'bar_mid_empty': 1587259039505580245,
                         'bar_right_full': 1587259045503570010,
                         'bar_right_empty': 1587259050981326870,
                         'bar_left_at1': 1587719394740404315,
                         'bar_left_at2': 1587719396225323136,
                         'bar_left_at3': 1587719398058106900,
                         'bar_mid_at1': 1587719399656263824,
                         'bar_mid_at2': 1587719401564536882,
                         'bar_mid_at3': 1587719403129151598,
                         'bar_right_at1': 1587719404500820039,
                         'bar_right_at2': 1587719406065164319,
                         'bar_right_at3': 1587719407541686374,
                         'shazam_loading': 1587723733252972596}}
ASSET_NAMES = {'1547018483940982844': {'diag_backup': 'diag_backup_md098cb',
                         'diag_bug': 'diag_bug_m1758d4',
                         'diag_latency': 'diag_latency_m1901c9',
                         'diag_server': 'diag_server_m7dcbc5',
                         'diag_uptime': 'diag_uptime_m9ef836',
                         'lastfm_brand': 'lastfm_brand_m664d63',
                         'lastfm_loved': 'lastfm_loved_m4483a1',
                         'lastfm_scrobble': 'lastfm_scrobble_mec9dd3',
                         'lastfm_top': 'lastfm_top_m4ee454',
                         'mod_ban': 'mod_ban_me91bb4',
                         'mod_kick': 'mod_kick_macb8e2',
                         'mod_lock': 'mod_lock_m698ed1',
                         'mod_timeout': 'mod_timeout_mb2e92d',
                         'mod_unlock': 'mod_unlock_m679607',
                         'mod_warn': 'mod_warn_m578407',
                         'giveaway_gift': 'giveaway_gift_m5cd0ac',
                         'staff_hammer': 'staff_hammer_m3fd88b',
                         'music_lyrics': 'music_lyrics_m66e5cc',
                         'music_sync': 'music_sync_mf6595e',
                         'statsfm_logo': 'statsfm_logo_m3253d2',
                         'music_repeat_on': 'music_repeat_on_m00f9d2',
                         'music_repeat_one': 'music_repeat_one_m217afc',
                         'music_pause': 'music_pause_m859362',
                         'music_play': 'music_play_mf15275',
                         'music_queue': 'music_queue_m66cfa0',
                         'music_repeat': 'music_repeat_m5c7435',
                         'music_shuffle': 'music_shuffle_me1d655',
                         'music_skip': 'music_skip_m0ea976',
                         'music_volume': 'music_volume_m13e66f',
                         'recovery_restore': 'recovery_restore_m93215b',
                         'reply_error': 'reply_error_m87f189',
                         'reply_help': 'reply_help_m2cf317',
                         'reply_info': 'reply_info_m053623',
                         'reply_loading': 'reply_loading_mabf689',
                         'reply_success': 'reply_success_m0d9e15',
                         'security_panic': 'security_panic_mbab53e',
                         'starboard_featured': 'starboard_featured_mf5e574',
                         'starboard_pin': 'starboard_pin_m8d87e9',
                         'starboard_star': 'starboard_star_m044fc6',
                         'ticket_open': 'ticket_open_ma371a1',
                         'voice_block': 'voice_block_m91b207',
                         'voice_claim': 'voice_claim_mee1eae',
                         'voice_hide': 'voice_hide_me7d164',
                         'voice_limit': 'voice_limit_m11738c',
                         'voice_permit': 'voice_permit_mf1637a',
                         'voice_rename': 'voice_rename_m31a996',
                         'voice_reveal': 'voice_reveal_m1ffe3f',
                         'voice_room': 'voice_room_mb1b57a',
                         'voice_transfer': 'voice_transfer_m6ba100',
                         'app_instagram': 'app_instagram_m1e8604',
                         'app_tiktok': 'app_tiktok_mc49440',
                         'app_x': 'app_x_m082934',
                         'app_soundcloud': 'app_soundcloud_mc5c693',
                         'app_youtube': 'app_youtube_m6baba2',
                         'log_role_add': 'log_role_add_m51c479',
                         'log_role_remove': 'log_role_remove_m59de2b',
                         'log_role_edit': 'log_role_edit_m0b6659',
                         'log_channel_add': 'log_channel_add_m45608a',
                         'log_channel_remove': 'log_channel_remove_m7fd7f7',
                         'log_channel_edit': 'log_channel_edit_m87a15f',
                         'log_member_edit': 'log_member_edit_m235de2',
                         'log_member_join': 'log_member_join_m9343bc',
                         'log_member_leave': 'log_member_leave_m45f5bf',
                         'log_message_remove': 'log_message_remove_mfebb4b',
                         'log_message_edit': 'log_message_edit_md3f64a',
                         'log_message_clear': 'log_message_clear_mfc9200',
                         'log_busy': 'log_busy_m81df05',
                         'log_by': 'log_by_maa79c0',
                         'log_note': 'log_note_m2e57df',
                         'log_plus': 'log_plus_md7f9fe',
                         'log_minus': 'log_minus_m7ed01a',
                         'backup_box': 'backup_box_m1cb893',
                         'step_done': 'step_done_ma9fac5',
                         'step_now': 'step_now_m95d621',
                         'step_wait': 'step_wait_md2fb61',
                         'step_stop': 'step_stop_m15ff18',
                         'bar_left_full': 'bar_left_full_mf32829',
                         'bar_left_empty': 'bar_left_empty_m4494fe',
                         'bar_mid_full': 'bar_mid_full_me53119',
                         'bar_mid_empty': 'bar_mid_empty_mbb1d65',
                         'bar_right_full': 'bar_right_full_mc81027',
                         'bar_right_empty': 'bar_right_empty_m827e53',
                         'bar_left_at1': 'bar_left_at1_m56c635',
                         'bar_left_at2': 'bar_left_at2_m4bb858',
                         'bar_left_at3': 'bar_left_at3_m354af9',
                         'bar_mid_at1': 'bar_mid_at1_mf99535',
                         'bar_mid_at2': 'bar_mid_at2_m273265',
                         'bar_mid_at3': 'bar_mid_at3_m5bb5bc',
                         'bar_right_at1': 'bar_right_at1_m1046c1',
                         'bar_right_at2': 'bar_right_at2_mdb96be',
                         'bar_right_at3': 'bar_right_at3_mfa79d1'},
 '1575483811410616351': {'diag_backup': 'diag_backup_md098cb',
                         'diag_bug': 'diag_bug_m1758d4',
                         'diag_latency': 'diag_latency_m1901c9',
                         'diag_server': 'diag_server_m7dcbc5',
                         'diag_uptime': 'diag_uptime_m9ef836',
                         'lastfm_brand': 'lastfm_brand_m664d63',
                         'lastfm_loved': 'lastfm_loved_m4483a1',
                         'lastfm_scrobble': 'lastfm_scrobble_mec9dd3',
                         'lastfm_top': 'lastfm_top_m4ee454',
                         'mod_ban': 'mod_ban_me91bb4',
                         'mod_kick': 'mod_kick_macb8e2',
                         'mod_lock': 'mod_lock_m698ed1',
                         'mod_timeout': 'mod_timeout_mb2e92d',
                         'mod_unlock': 'mod_unlock_m679607',
                         'mod_warn': 'mod_warn_m578407',
                         'giveaway_gift': 'giveaway_gift_m5cd0ac',
                         'staff_hammer': 'staff_hammer_m3fd88b',
                         'music_lyrics': 'music_lyrics_m66e5cc',
                         'music_sync': 'music_sync_mf6595e',
                         'statsfm_logo': 'statsfm_logo_m3253d2',
                         'music_repeat_on': 'music_repeat_on_m00f9d2',
                         'music_repeat_one': 'music_repeat_one_m217afc',
                         'music_pause': 'music_pause_m859362',
                         'music_play': 'music_play_mf15275',
                         'music_queue': 'music_queue_m66cfa0',
                         'music_repeat': 'music_repeat_m5c7435',
                         'music_shuffle': 'music_shuffle_me1d655',
                         'music_skip': 'music_skip_m0ea976',
                         'music_volume': 'music_volume_m13e66f',
                         'recovery_restore': 'recovery_restore_m93215b',
                         'reply_error': 'reply_error_m87f189',
                         'reply_help': 'reply_help_m2cf317',
                         'reply_info': 'reply_info_m053623',
                         'reply_loading': 'reply_loading_mabf689',
                         'reply_success': 'reply_success_m0d9e15',
                         'security_panic': 'security_panic_mbab53e',
                         'starboard_featured': 'starboard_featured_mf5e574',
                         'starboard_pin': 'starboard_pin_m8d87e9',
                         'starboard_star': 'starboard_star_m044fc6',
                         'ticket_open': 'ticket_open_ma371a1',
                         'voice_block': 'voice_block_m91b207',
                         'voice_claim': 'voice_claim_mee1eae',
                         'voice_hide': 'voice_hide_me7d164',
                         'voice_limit': 'voice_limit_m11738c',
                         'voice_permit': 'voice_permit_mf1637a',
                         'voice_rename': 'voice_rename_m31a996',
                         'voice_reveal': 'voice_reveal_m1ffe3f',
                         'voice_room': 'voice_room_mb1b57a',
                         'voice_transfer': 'voice_transfer_m6ba100',
                         'app_instagram': 'app_instagram_m1e8604',
                         'app_tiktok': 'app_tiktok_mc49440',
                         'app_x': 'app_x_m082934',
                         'app_soundcloud': 'app_soundcloud_mc5c693',
                         'app_youtube': 'app_youtube_m6baba2',
                         'log_role_add': 'log_role_add_m51c479',
                         'log_role_remove': 'log_role_remove_m59de2b',
                         'log_role_edit': 'log_role_edit_m0b6659',
                         'log_channel_add': 'log_channel_add_m45608a',
                         'log_channel_remove': 'log_channel_remove_m7fd7f7',
                         'log_channel_edit': 'log_channel_edit_m87a15f',
                         'log_member_edit': 'log_member_edit_m235de2',
                         'log_member_join': 'log_member_join_m9343bc',
                         'log_member_leave': 'log_member_leave_m45f5bf',
                         'log_message_remove': 'log_message_remove_mfebb4b',
                         'log_message_edit': 'log_message_edit_md3f64a',
                         'log_message_clear': 'log_message_clear_mfc9200',
                         'log_busy': 'log_busy_m81df05',
                         'log_by': 'log_by_maa79c0',
                         'log_note': 'log_note_m2e57df',
                         'log_plus': 'log_plus_md7f9fe',
                         'log_minus': 'log_minus_m7ed01a',
                         'backup_box': 'backup_box_m1cb893',
                         'step_done': 'step_done_ma9fac5',
                         'step_now': 'step_now_m95d621',
                         'step_wait': 'step_wait_md2fb61',
                         'step_stop': 'step_stop_m15ff18',
                         'bar_left_full': 'bar_left_full_mf32829',
                         'bar_left_empty': 'bar_left_empty_m4494fe',
                         'bar_mid_full': 'bar_mid_full_me53119',
                         'bar_mid_empty': 'bar_mid_empty_mbb1d65',
                         'bar_right_full': 'bar_right_full_mc81027',
                         'bar_right_empty': 'bar_right_empty_m827e53',
                         'bar_left_at1': 'bar_left_at1_m56c635',
                         'bar_left_at2': 'bar_left_at2_m4bb858',
                         'bar_left_at3': 'bar_left_at3_m354af9',
                         'bar_mid_at1': 'bar_mid_at1_mf99535',
                         'bar_mid_at2': 'bar_mid_at2_m273265',
                         'bar_mid_at3': 'bar_mid_at3_m5bb5bc',
                         'bar_right_at1': 'bar_right_at1_m1046c1',
                         'bar_right_at2': 'bar_right_at2_mdb96be',
                         'bar_right_at3': 'bar_right_at3_mfa79d1'}}
LOGICAL_NAMES = {'diag_backup_md098cb': 'diag_backup',
 'diag_bug_m1758d4': 'diag_bug',
 'diag_latency_m1901c9': 'diag_latency',
 'diag_server_m7dcbc5': 'diag_server',
 'diag_uptime_m9ef836': 'diag_uptime',
 'lastfm_brand_m664d63': 'lastfm_brand',
 'lastfm_loved_m4483a1': 'lastfm_loved',
 'lastfm_scrobble_mec9dd3': 'lastfm_scrobble',
 'lastfm_top_m4ee454': 'lastfm_top',
 'mod_ban_me91bb4': 'mod_ban',
 'mod_kick_macb8e2': 'mod_kick',
 'mod_lock_m698ed1': 'mod_lock',
 'mod_timeout_mb2e92d': 'mod_timeout',
 'mod_unlock_m679607': 'mod_unlock',
 'mod_warn_m578407': 'mod_warn',
 'giveaway_gift_m5cd0ac': 'giveaway_gift',
 'staff_hammer_m3fd88b': 'staff_hammer',
 'music_lyrics_m66e5cc': 'music_lyrics',
 'music_sync_mf6595e': 'music_sync',
 'statsfm_logo_m3253d2': 'statsfm_logo',
 'music_repeat_on_m00f9d2': 'music_repeat_on',
 'music_repeat_one_m217afc': 'music_repeat_one',
 'music_pause_m859362': 'music_pause',
 'music_play_mf15275': 'music_play',
 'music_queue_m66cfa0': 'music_queue',
 'music_repeat_m5c7435': 'music_repeat',
 'music_shuffle_me1d655': 'music_shuffle',
 'music_skip_m0ea976': 'music_skip',
 'music_volume_m13e66f': 'music_volume',
 'recovery_restore_m93215b': 'recovery_restore',
 'reply_error_m87f189': 'reply_error',
 'reply_help_m2cf317': 'reply_help',
 'reply_info_m053623': 'reply_info',
 'reply_loading_mabf689': 'reply_loading',
 'reply_success_m0d9e15': 'reply_success',
 'security_panic_mbab53e': 'security_panic',
 'starboard_featured_mf5e574': 'starboard_featured',
 'starboard_pin_m8d87e9': 'starboard_pin',
 'starboard_star_m044fc6': 'starboard_star',
 'ticket_open_ma371a1': 'ticket_open',
 'voice_block_m91b207': 'voice_block',
 'voice_claim_mee1eae': 'voice_claim',
 'voice_hide_me7d164': 'voice_hide',
 'voice_limit_m11738c': 'voice_limit',
 'voice_permit_mf1637a': 'voice_permit',
 'voice_rename_m31a996': 'voice_rename',
 'voice_reveal_m1ffe3f': 'voice_reveal',
 'voice_room_mb1b57a': 'voice_room',
 'voice_transfer_m6ba100': 'voice_transfer',
 'app_instagram_m1e8604': 'app_instagram',
 'app_tiktok_mc49440': 'app_tiktok',
 'app_x_m082934': 'app_x',
 'app_soundcloud_mc5c693': 'app_soundcloud',
 'app_youtube_m6baba2': 'app_youtube',
  'log_role_add_m51c479': 'log_role_add',
  'log_role_remove_m59de2b': 'log_role_remove',
  'log_role_edit_m0b6659': 'log_role_edit',
  'log_channel_add_m45608a': 'log_channel_add',
  'log_channel_remove_m7fd7f7': 'log_channel_remove',
  'log_channel_edit_m87a15f': 'log_channel_edit',
  'log_member_edit_m235de2': 'log_member_edit',
  'log_member_join_m9343bc': 'log_member_join',
  'log_member_leave_m45f5bf': 'log_member_leave',
  'log_message_remove_mfebb4b': 'log_message_remove',
  'log_message_edit_md3f64a': 'log_message_edit',
  'log_message_clear_mfc9200': 'log_message_clear',
  'log_busy_m81df05': 'log_busy',
  'log_by_maa79c0': 'log_by',
  'log_note_m2e57df': 'log_note',
  'log_plus_md7f9fe': 'log_plus',
  'log_minus_m7ed01a': 'log_minus',
  'backup_box_m1cb893': 'backup_box',
  'step_done_ma9fac5': 'step_done',
  'step_now_m95d621': 'step_now',
  'step_wait_md2fb61': 'step_wait',
  'step_stop_m15ff18': 'step_stop',
  'bar_left_full_mf32829': 'bar_left_full',
  'bar_left_empty_m4494fe': 'bar_left_empty',
  'bar_mid_full_me53119': 'bar_mid_full',
  'bar_mid_empty_mbb1d65': 'bar_mid_empty',
  'bar_right_full_mc81027': 'bar_right_full',
  'bar_right_empty_m827e53': 'bar_right_empty',
  'bar_left_at1_m56c635': 'bar_left_at1',
  'bar_left_at2_m4bb858': 'bar_left_at2',
  'bar_left_at3_m354af9': 'bar_left_at3',
  'bar_mid_at1_mf99535': 'bar_mid_at1',
  'bar_mid_at2_m273265': 'bar_mid_at2',
  'bar_mid_at3_m5bb5bc': 'bar_mid_at3',
  'bar_right_at1_m1046c1': 'bar_right_at1',
  'bar_right_at2_mdb96be': 'bar_right_at2',
  'bar_right_at3_mfa79d1': 'bar_right_at3'}
_active = {}
_ICON_PREFIXES = {
    "⚠️": "mod_warn",
    "⚠": "mod_warn",
    "✅": "reply_success",
    "❌": "reply_error",
    "❤️": "lastfm_loved",
    "⏳": "mod_timeout",
}


async def activate(bot):
    _active.clear()
    expected = MAPPINGS.get(str(bot.application_id))
    if not expected:
        return
    try:
        entries = await asyncio.wait_for(bot.fetch_application_emojis(), timeout=5)
    except (discord.HTTPException, OSError, TimeoutError):
        return
    logical_names = {ASSET_NAMES.get(str(bot.application_id), {}).get(name, name): name for name in expected}
    _active.update(
        (name, entry)
        for entry in entries
        if (name := logical_names.get(entry.name)) is not None
        and expected.get(name) == entry.id
        and entry.available
        and (not entry.animated or name == "shazam_loading")
    )

    animated_id = os.getenv("ACTUALIC_SHAZAM_EMOJI_ID", "")
    for entry in entries:
        if entry.available and entry.animated and entry.name == "shazam_loading" and str(entry.id) == animated_id:
            _active["shazam_loading"] = entry
            break


def icon(name, fallback=None):
    return _active.get(name, fallback)


def prefix(name, text, *, limit=4096):
    emoji = icon(name)
    if emoji is None:
        return text
    result = f"{emoji} {text}" if text else str(emoji)
    return result if len(result) <= limit else text


def replace_leading(text, *, limit=4096):
    if isinstance(text, str):
        for original, name in _ICON_PREFIXES.items():
            if text.startswith(original):
                emoji = icon(name)
                result = (
                    str(emoji) + text[len(original) :] if emoji is not None else text
                )
                return result if len(result) <= limit else text
    return text


ACCENTS = {
    **dict.fromkeys(("music_play", "music_pause", "music_queue", "music_repeat",
                     "music_shuffle", "music_skip", "music_volume", "music_lyrics", "reply_help",
                     "reply_loading", "starboard_featured", "giveaway_gift", "staff_hammer"), 0xDDD1FF),
    **dict.fromkeys(("diag_backup", "diag_server", "diag_uptime", "reply_info", "ticket_open", "music_sync"), 0x60D9FA),
    **dict.fromkeys(("diag_bug", "reply_success"), 0xCEFFE3),
    **dict.fromkeys(("diag_latency", "mod_warn", "mod_timeout", "mod_lock",
                     "starboard_star", "backup_box"), 0xFFD263),
    **dict.fromkeys(("lastfm_brand", "lastfm_loved", "lastfm_scrobble",
                     "starboard_pin"), 0xFFCAD5),
    **dict.fromkeys(("reply_error", "mod_ban"), 0xFF718F),
    "lastfm_top": 0xFFD263,
    **dict.fromkeys(("mod_kick", "security_panic"), 0xFF9B62),
    **dict.fromkeys(("mod_unlock", "recovery_restore"), 0xCEFFE3),
    **dict.fromkeys(("voice_room", "voice_rename", "voice_limit", "voice_transfer"), 0xDDD1FF),
    **dict.fromkeys(("voice_hide", "voice_reveal"), 0x60D9FA),
    "voice_permit": 0xCEFFE3,
    "voice_block": 0xFF718F,
    "voice_claim": 0xFFD263,
}

COMMAND_ACCENTS = {
    "serverinfo": ("starboard_star", "⭐"),
    "botinfo": ("diag_bug", "🤖"),
    "uptime": ("diag_uptime", "🕒"),
    "ban": ("mod_ban", "🚫"),
    "kick": ("mod_kick", "↪️"),
    "mute": ("mod_timeout", "⏱️"),
    "warn": ("mod_warn", "⚠️"),
    "role": ("reply_info", "ℹ️"),
    "recovermessages": ("recovery_restore", "🔎"),
    "queue": ("music_queue", "🎵"),
    "play": ("music_play", "▶️"),
    "starboard": ("starboard_star", "⭐"),
    "backup": ("diag_backup", "💾"),
    "help": ("reply_help", "❔"),
    "unmute": ("mod_timeout", None),
    **dict.fromkeys(("purge", "unban", "nickname"), ("reply_success", None)),
    "timeoutlist": ("mod_timeout", None),
    "lock": ("mod_lock", None),
    "unlock": ("mod_unlock", None),
    "ticketpanel": ("ticket_open", None),
    "ticket": ("ticket_open", None),
    "cases": ("mod_warn", None),
    "casefind": ("mod_warn", None),
    "casehistory": ("mod_warn", None),
    "modstats": ("mod_warn", None),
    "ms": ("mod_warn", None),
    **dict.fromkeys(("security", "protection", "antinuke", "panic", "scam", "honeypot", "badwords",
                     "imagescan", "quarantine", "automod", "doctor", "incidents", "verification"),
                    ("security_panic", None)),
    "volume": ("music_volume", None),
    "nowplaying": ("music_play", None),
    "skip": ("music_skip", None),
    "shuffle": ("music_shuffle", None),
    "loop": ("music_repeat", None),
    "pause": ("music_pause", None),
    "rank": ("starboard_featured", None),
    "leaderboard": ("starboard_featured", None),
}
CATEGORY_ICONS = {
    "Music": "music_play",
    "Last.fm": "lastfm_scrobble",
    "Moderation": "mod_warn",
    "Staff & safety": "security_panic",
    "Community": "starboard_star",
    "Server tools": "diag_server",
    "Economy": "lastfm_top",
    "Fun": "starboard_featured",
    "Utilities": "diag_uptime",
}


PLAIN_TITLES = frozenset({"bible", "quran", "search", "avatar", "ui", "userinfo", "randomwiki", "shazam"})


def category_icon(command):
    from core.help_catalogue import CATEGORIES

    if command in PLAIN_TITLES:
        return None
    for category, names in CATEGORIES.items():
        if command in names:
            return CATEGORY_ICONS.get(category)
    return None


ALARMING = frozenset({"reply_success", "mod_warn", "mod_ban", "mod_kick", "mod_timeout", "security_panic"})


def lead(embed, command, *, done=False):
    from core import theme

    text = embed.description
    if embed.title or embed.author.name or not text or starts_with_emoji(text) or text.startswith(">"):
        return embed
    colour = embed.colour.value if embed.colour is not None else None
    if done or colour == theme.SUCCESS:
        mark = "✅"
    elif colour == theme.WARNING:
        mark = "⚠️"
    elif colour == theme.ERROR:
        mark = "❌"
    else:
        name = COMMAND_ACCENTS.get(command, (None,))[0] or category_icon(command)
        if name is None or name in ALARMING:
            name = "reply_info"
        plain = command in PLAIN_TITLES or command == "fm" or name == CATEGORY_ICONS["Fun"]
        mark = None if plain else icon(name)
    if not mark:
        return embed
    display = embed.copy()
    display.description = f"{mark} {text}"[:4096]
    if colour in {None, theme.PRIMARY, theme.SECURITY}:
        display.colour = emoji_colour(display.description) or colour
    return display


def starts_with_emoji(text):
    import unicodedata

    return bool(text) and (text[0] == "<" or unicodedata.category(text[0]) == "So")

def leading_icon(text):
    if isinstance(text, str):
        text = text.lstrip("# ")
        for original, name in _ICON_PREFIXES.items():
            if text.startswith(original):
                return name
        if text.startswith("<:"):
            name = text[2:].partition(":")[0]
            name = LOGICAL_NAMES.get(name, name)
            emoji = icon(name)
            if emoji is not None and text.startswith(str(emoji)):
                return name
    return None


def emoji_colour(*texts):
    return ACCENTS.get(next((name for text in texts if (name := leading_icon(text))), None))


def decorate_embed(embed, command):
    from core import theme

    if command == "ping":
        return embed
    colour = embed.colour.value if embed.colour is not None else None
    ordinary = colour in {None, theme.PRIMARY, theme.SUCCESS}
    if not ordinary and colour != theme.SECURITY:
        return embed
    name = leading_icon(embed.title) or leading_icon(embed.description)
    prefix = None
    if name is None and embed.title and not starts_with_emoji(embed.title):
        if command in COMMAND_ACCENTS:
            name, fallback = COMMAND_ACCENTS[command]
        else:
            name, fallback = category_icon(command), None
        prefix = icon(name, fallback) if name else None
        if prefix is None or len(f"{prefix} {embed.title}") > 256:
            name = prefix = None
    recolour = ordinary and name in ACCENTS
    if not recolour and prefix is None:
        return embed
    display = embed.copy()
    if recolour:
        display.colour = ACCENTS[name]
    if prefix:
        display.title = f"{prefix} {display.title}"
    return display
