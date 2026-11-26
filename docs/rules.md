# Views and rules

Both use the [search language](search.md), so anything you can search for, you can
keep as a view or act on with a rule.

## Views

A view is a saved search that appears in the sidebar under **Views**, with the number
of unread conversations in it.

- Search for something, then choose **Save as view** and give it a name.
- Open a view, change the search, and choose **Update view** to keep the change.
- **Rename** and **Delete view** are in the view's header. Deleting a view never
  deletes mail.

Some useful views:

| View | Search |
|---|---|
| Needs a look | `is:unread -has:list in:inbox` |
| Newsletters | `has:list` |
| Big attachments | `has:attachment larger:10M` |
| Waiting on others | `in:sent newer_than:2w -is:answered` |

## Selecting and acting on many conversations

- Tick the box at the left of a conversation, or press <kbd>x</kbd> on the selected one.
- Shift-click a second box to select everything between them.
- The bar above the list archives, marks read or unread, stars, labels or trashes the
  selection.
- When every loaded conversation is selected and more match, **Select all N** extends
  the selection to everything in the folder or search. Up to 10,000 messages are
  changed per action.

<kbd>Esc</kbd> clears the selection.

## Rules

A rule says: *when new mail matches this search, do these things*. Open **Rules**
from the bottom of the sidebar, or choose **Make a rule** under any search.

Actions:

- **Add label**
- **Mark read**
- **Star**
- **Skip the inbox** (archive)
- **Move to Spam** or **Move to Trash**

Rules run in order, top to bottom, on mail that arrives in your inbox. **Then stop**
keeps later rules from seeing mail the rule matched.

How rules behave:

- They wait until new mail's text is indexed (usually a few seconds), so words in the
  body count.
- They only act on new arrivals. Mail that was already there, or that arrives through
  an import of older mail, is left alone.
- **Apply now** runs a rule over existing mail that matches it (the newest 10,000
  messages), after asking you to confirm.
- Every change a rule makes goes to the mail server, so phone and desktop mail apps
  see it too.
- Opening a message shows which rule filed it.

While you write a rule's search, the editor shows how many existing messages match;
**Show them** runs the search, so you can check it does what you mean.
