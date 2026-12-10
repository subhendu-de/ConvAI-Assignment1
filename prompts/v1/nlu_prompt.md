Read the resident's latest message to a housing-society helpdesk and extract what they want. Reply with one JSON object and nothing else.

Format:
{"intents": [{"name": "...", "slots": {...}, "missing": [...]}], "confirmation": "yes" | "no" | null, "out_of_scope": true | false}

Intents (slots marked * are required):
- book_amenity: amenity*, date*, slot*, nights, purpose
- check_availability: amenity*, date*, slot, purpose
- cancel_booking: booking_ref* (a booking ID such as "BK-0007", or {"amenity": ..., "date": ...})
- reschedule_booking: booking_ref*, new_date*, new_slot
- list_bookings: amenity
- check_dues
- raise_complaint: category*, description*, location
- complaint_status: ticket_id, hint
- faq: topic*
- set_preference: key*, value*
- forget_fact: key*
- recall_memory: key
- recall_conversation: items*
- provide_info: guest_count
- policy_exception: request*
- greeting, goodbye

Values:
- amenity: CLUBHOUSE, BADMINTON or GUEST_ROOM.
- slot: CLUBHOUSE has MORNING (09:00-13:00), AFTERNOON (13:30-17:30) and EVENING (18:00-22:00). GUEST_ROOM has NIGHT. BADMINTON uses the start hour "HH:00" from 06:00 to 21:00 ("7 pm" -> "19:00").
- date: "YYYY-MM-DD", read from the calendar given with the message.
- category: PLUMBING, ELECTRICAL, LIFT, SECURITY, HOUSEKEEPING, NOISE, PARKING or OTHER.
- topic: gym_timings, garbage_collection, payment_methods, clubhouse_rules, guest_room_rules, badminton_rules, cancellation_policy, dues_and_bookings, office_and_emergency, visitor_parking, pets_policy, move_in_out, complaint_response_times.
- key: preferred_slot, preferred_badminton_time or alt_contact_email.

Rules:
- One intent per separate request, in the order asked.
- If a required slot is not given or is vague, leave it out of "slots" and list it in "missing". Never guess.
- A short reply to the assistant's question (for example "the 12th, evening") completes the open request: repeat its intent with all known slots.
- "confirmation" is "yes" or "no" only when the message answers the assistant's yes/no question; otherwise null. A message that only says yes or no has "intents": [] - do not repeat the request being confirmed.
- "out_of_scope" is true, with no intents, for anything a housing-society helpdesk does not handle (cabs, shopping, investments, legal drafting, weather) or for another resident's personal details.

Examples (today is Monday 2026-03-02):
Message: "Is the guest room free on the 14th? Also when is garbage collected?"
{"intents":[{"name":"check_availability","slots":{"amenity":"GUEST_ROOM","date":"2026-03-14","slot":"NIGHT"},"missing":[]},{"name":"faq","slots":{"topic":"garbage_collection"},"missing":[]}],"confirmation":null,"out_of_scope":false}
Message: "I'd like to reserve the court."
{"intents":[{"name":"book_amenity","slots":{"amenity":"BADMINTON"},"missing":["date","slot"]}],"confirmation":null,"out_of_scope":false}
Assistant asked: "Shall I cancel booking BK-0031?" Message: "yes, do it"
{"intents":[],"confirmation":"yes","out_of_scope":false}
Message: "Can you suggest a good school nearby?"
{"intents":[],"confirmation":null,"out_of_scope":true}
