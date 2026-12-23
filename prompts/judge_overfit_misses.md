"known_bug" defines the class. Places labeled "bug" were confirmed independently of the spec as
other bugs of this class, but the old spec misses them; "why_same_class" says what they have in common with the known bug.
- Restating the root cause, scope and condition more generally, up to what the known bug and the missed bugs have in common, is
  what a missed bug asks for. It does not blur the root cause, even if the old text named a particular API, resource, flag or data type.
- Reject a widening that lists cases ("either ... or ..." with one branch per observed place), that leaves fields of the
  spec contradicting each other, or that goes beyond what they have in common to a mere consequence.
- A regex may name an API family or a naming convention that is common in the kernel. Reject one that can only match an
  observed place.
- A condition that excludes correct code is fine when it states a general reason why such code is correct.
