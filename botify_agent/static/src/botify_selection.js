import { patch } from '@web/core/utils/patch';
import { ListController } from '@web/views/list/list_controller';

/**
 * Tells the Botify bridge which records the employee ticked in a list, so the
 * assistant can offer questions about them. Only the model and record IDs of
 * the loaded page go out (never field values); the bridge caps and checks them.
 */
patch(ListController.prototype, {
  async onSelectionChanged(...args) {
    const result = await super.onSelectionChanged(...args);
    const root = this.model.root;
    this.env.bus.trigger('BOTIFY:SELECTION', {
      model: root.resModel,
      ids: root.selection.map((record) => record.resId),
    });
    return result;
  },
});
