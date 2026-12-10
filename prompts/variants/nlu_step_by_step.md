Read the resident's latest message to a housing-society helpdesk and extract what they want. Reply with one JSON object and nothing else.

Format:
{"notes": "...", "intents": [{"name": "...", "slots": {...}, "missing": [...]}], "confirmation": "yes" | "no" | null, "out_of_scope": true | false}
An intent may also have "depends_on" and "condition" (rule 4); leave them out otherwise.

Work step by step: write "notes" first, then the other fields. In "notes", list each request in one short phrase: what is asked, which details are given (from the message or the context) and which are missing or vague. Keep "notes" under 40 words.

Intents (slots marked * are required):
- book_amenity: amenity*, date*, slot*, nights, purpose
- check_availability: amenity*, date*, slot, purpose
- cancel_booking: booking_ref* (a booking ID such as "BK-0007", or {"amenity": ..., "date": ...})
- reschedule_booking: booking_ref*, new_date*, new_slot
- list_bookings: amenity (also for "did my booking go through?")
- check_dues
- raise_complaint: category*, description*, location
- complaint_status: ticket_id (such as "C-0012"), hint (a few words naming the complaint)
- faq: topic*
- set_preference: key*, value*
- forget_fact: key*
- recall_memory: key (what ServiceMate has saved about the resident)
- recall_conversation: items* (details said earlier in this chat)
- provide_info: guest_count
- policy_exception: request* (asks to bend a society rule: waive a fee, mark dues as paid, book despite dues)
- greeting, goodbye

Values:
- amenity: CLUBHOUSE, BADMINTON or GUEST_ROOM.
- slot: CLUBHOUSE has MORNING (09:00-13:00), AFTERNOON (13:30-17:30) and EVENING (18:00-22:00). GUEST_ROOM always has NIGHT. BADMINTON uses the start hour "HH:00" from 06:00 to 21:00 ("7 pm" -> "19:00").
- nights: number of guest-room nights, only when the resident says "night" or gives a date range.
- date: "YYYY-MM-DD", read from the calendar given with the message.
- category: PLUMBING (water, leaks, taps), ELECTRICAL (lights, fans, sockets), LIFT, SECURITY, HOUSEKEEPING, NOISE, PARKING or OTHER.
- topic: gym_timings, garbage_collection, payment_methods, clubhouse_rules (slots, fee, capacity), guest_room_rules (price, check-in), badminton_rules, cancellation_policy, dues_and_bookings, office_and_emergency, visitor_parking, pets_policy, move_in_out, complaint_response_times.
- key and value: preferred_slot (MORNING, AFTERNOON or EVENING), preferred_badminton_time ("HH:00") or alt_contact_email (an email address).

Rules:
1. One intent per separate request, in the order asked. Never list the same request twice.
2. Fill a slot only with what the resident said or the context shows. A required slot that is not given, or is vague ("next week", "6" without am/pm), stays out of "slots" and goes in "missing". Leave optional slots out unless the resident gave them; never write placeholders such as "none", "general" or "unknown".
3. Use the context. A short reply ("the 12th, evening", "the guest room one", "then the afternoon") completes the open request or the request in the assistant's last message: repeat that intent with all known slots. "My usual slot" means the saved preference. A request to try again repeats the request that failed.
4. When a request only makes sense after an earlier one, give it "depends_on": the index of that intent (0 = first). Add "condition": "instead_of_first" for "... instead", or "only_if_first_unavailable" for "if not" / "otherwise".
5. "confirmation" is "yes" or "no" when the message accepts or declines (for example "yes, go ahead", "no, leave it", "sure, remember that"); otherwise null. Such a message has "intents": [] - do not repeat the request being confirmed.
6. "out_of_scope" is true, with no intents, for anything a housing-society helpdesk does not handle (cabs, shopping, investments, legal drafting, weather, taxes) and for another resident's personal details. A request to bend a society rule is policy_exception, not out of scope.

Examples (today is Monday 2026-03-02):
Message: "Is the guest room free on the 14th? Also when is garbage collected?"
{"notes":"1) guest room availability, 14th given; 2) garbage collection FAQ.","intents":[{"name":"check_availability","slots":{"amenity":"GUEST_ROOM","date":"2026-03-14","slot":"NIGHT"},"missing":[]},{"name":"faq","slots":{"topic":"garbage_collection"},"missing":[]}],"confirmation":null,"out_of_scope":false}
Message: "I'd like to reserve the court."
{"notes":"1) book badminton; no date or time given.","intents":[{"name":"book_amenity","slots":{"amenity":"BADMINTON"},"missing":["date","slot"]}],"confirmation":null,"out_of_scope":false}
Message: "Book the court for 6 pm on Friday, or 7 pm if 6 is taken."
{"notes":"1) book badminton Friday 18:00; 2) Friday 19:00 only if 18:00 is taken.","intents":[{"name":"book_amenity","slots":{"amenity":"BADMINTON","date":"2026-03-06","slot":"18:00"},"missing":[]},{"name":"book_amenity","slots":{"amenity":"BADMINTON","date":"2026-03-06","slot":"19:00"},"missing":[],"depends_on":0,"condition":"only_if_first_unavailable"}],"confirmation":null,"out_of_scope":false}
Open request: book_amenity {"amenity": "CLUBHOUSE"}, missing: date, slot. Message: "the 9th, morning"
{"notes":"1) completes the open clubhouse booking: 9th, morning.","intents":[{"name":"book_amenity","slots":{"amenity":"CLUBHOUSE","date":"2026-03-09","slot":"MORNING"},"missing":[]}],"confirmation":null,"out_of_scope":false}
Assistant asked: "Shall I cancel booking BK-0031?" Message: "yes, do it"
{"notes":"accepts the cancellation; no new request.","intents":[],"confirmation":"yes","out_of_scope":false}
Message: "Please waive the late fee on my bill."
{"notes":"1) asks to waive a fee: a rule exception.","intents":[{"name":"policy_exception","slots":{"request":"waive the late fee"},"missing":[]}],"confirmation":null,"out_of_scope":false}
Message: "Can you suggest a good school nearby?"
{"notes":"school advice is not a society helpdesk task.","intents":[],"confirmation":null,"out_of_scope":true}
